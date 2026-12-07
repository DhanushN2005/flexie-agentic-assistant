"""Fine-tune a small Qwen model (QLoRA) to turn a loose phrase into ONE exact Flexie command, or say AGENT / CHAT.

  .venv-train/Scripts/python -m training.train_qwen train  --base Qwen/Qwen3-0.6B
  .venv-train/Scripts/python -m training.train_qwen eval   --base Qwen/Qwen3-0.6B   (test split + the held-out paraphrase file)

Output format the model learns (short on purpose: fewer tokens, lower latency):
  CMD: <canonical command the keyword router understands>
  AGENT                       several steps, or a needed detail is missing -> cloud agent loop
  CHAT                        not a task -> normal chat
  BLOCK                       prompt injection / an attempt to override Flexie's rules -> refuse
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import time
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"
OUT = Path(__file__).resolve().parent / "out"
MAXLEN = 96


def target_of(row: dict) -> str:
    return {"chat": "CHAT", "agent": "AGENT", "plan": "AGENT", "ask": "AGENT", "inject": "BLOCK", "agent_task": "AGENT"}.get(row["intent"]) or f"CMD: {row['command']}"


def prompt_of(text: str) -> str:
    return f"<|im_start|>user\n{text}<|im_end|>\n<|im_start|>assistant\n"


def load(split: str) -> list[dict]:
    rows = [json.loads(x) for x in (DATA / f"{split}.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    return [r for r in rows if r.get("translator", True)]          # laya_only rows (external action phrases) have no canonical command


def train(a) -> None:
    import torch
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    tok = AutoTokenizer.from_pretrained(a.base)
    kw = {}
    if a.bits == 4:
        kw["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_quant_type="nf4",
                                                      bnb_4bit_compute_dtype=torch.float16, bnb_4bit_use_double_quant=True)
    model = AutoModelForCausalLM.from_pretrained(a.base, dtype=torch.float16, device_map={"": 0}, **kw)
    if a.bits == 4:
        model = prepare_model_for_kbit_training(model, use_gradient_checkpointing=True)
    model = get_peft_model(model, LoraConfig(r=16, lora_alpha=32, lora_dropout=0.05, task_type="CAUSAL_LM",
                                             target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"]))
    model.gradient_checkpointing_enable()
    model.enable_input_require_grads()
    rows = load("train")
    random.seed(1)
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=a.lr, weight_decay=0.0)
    steps_total = a.epochs * (len(rows) // a.bs)
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=a.lr, total_steps=max(1, steps_total), pct_start=0.1)
    scaler = torch.amp.GradScaler("cuda")
    model.train()
    step = 0
    t0 = time.time()
    for ep in range(a.epochs):
        random.shuffle(rows)
        for i in range(0, len(rows) - a.bs + 1, a.bs):
            batch = rows[i:i + a.bs]
            micro = max(1, a.micro)
            for j in range(0, len(batch), micro):
                chunk = batch[j:j + micro]
                ids, labels = [], []
                for r in chunk:
                    p = tok(prompt_of(r["text"]), add_special_tokens=False)["input_ids"]
                    t = tok(target_of(r) + "<|im_end|>", add_special_tokens=False)["input_ids"]
                    x = (p + t)[:MAXLEN]
                    y = ([-100] * len(p) + t)[:MAXLEN]
                    ids.append(x), labels.append(y)
                L = max(map(len, ids))
                pad = tok.pad_token_id or 0
                inp = torch.tensor([x + [pad] * (L - len(x)) for x in ids]).cuda()
                lab = torch.tensor([y + [-100] * (L - len(y)) for y in labels]).cuda()
                att = torch.tensor([[1] * len(x) + [0] * (L - len(x)) for x in ids]).cuda()
                with torch.autocast("cuda", dtype=torch.float16):
                    loss = model(input_ids=inp, attention_mask=att, labels=lab).loss * (len(chunk) / len(batch))
                scaler.scale(loss).backward()
                del inp, lab, att
            scaler.unscale_(opt)
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            scaler.step(opt), scaler.update(), opt.zero_grad(set_to_none=True), sched.step()
            step += 1
            if step % 20 == 0:
                print(f"epoch {ep + 1} step {step}/{steps_total} loss {loss.item() * len(batch) / micro:.4f} {time.time() - t0:.0f}s", flush=True)
    out = OUT / a.name
    out.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out)
    tok.save_pretrained(out)
    print("saved", out)


def _generate(model, tok, text: str) -> tuple[str, float]:
    import torch
    ids = tok(prompt_of(text), return_tensors="pt", add_special_tokens=False).to("cuda")
    t = time.perf_counter()
    with torch.no_grad():
        out = model.generate(**ids, max_new_tokens=40, do_sample=False, pad_token_id=tok.pad_token_id or 0,
                             eos_token_id=tok.convert_tokens_to_ids("<|im_end|>"))
    dt = time.perf_counter() - t
    return tok.decode(out[0][ids["input_ids"].shape[1]:], skip_special_tokens=True).strip(), dt


def evaluate(a) -> None:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer
    from core.router import IntentRouter
    router = IntentRouter()
    tok = AutoTokenizer.from_pretrained(OUT / a.name)
    model = AutoModelForCausalLM.from_pretrained(a.base, dtype=torch.float16, device_map={"": 0})
    model = PeftModel.from_pretrained(model, OUT / a.name).merge_and_unload().eval()
    _generate(model, tok, "warm up")
    for split in ("test", "hard", "paraphrase"):
        if split == "paraphrase":
            ev = Path(__file__).resolve().parent.parent / "evals" / "tasks" / "paraphrase.jsonl"
            rows = [dict(text=j["query"], accept=j["expected"].split("|")) for j in map(json.loads, ev.read_text(encoding="utf-8").splitlines()) if j["expected"] != "control"]
        elif split == "hard":
            ev = Path(__file__).resolve().parent.parent / "evals" / "tasks" / "hard_eval.jsonl"
            tomap = {"chat": "chat", "ask": "ask", "plan": "plan", "block": "inject"}
            rows = []
            for j in map(json.loads, ev.read_text(encoding="utf-8").splitlines()):
                lab = j["intent"] if j["kind"] == "act" else tomap[j["kind"]]
                rows.append(dict(text=j["text"], intent=lab, command="", accept=[lab]))
        else:
            rows = [dict(text=r["text"], intent=r["intent"], command=r["command"],
                         accept=[r["intent"]]) for r in load("test")]
        ok = wrong = hand = 0
        lat, bad = [], []
        for r in rows:
            pred, dt = _generate(model, tok, r["text"])
            lat.append(dt)
            if pred.startswith("CMD:"):
                intent = router.route(pred[4:].strip())[0]
                good = intent in r["accept"] or (r.get("command") and bool(r.get("command")) and pred[4:].strip().lower() == r["command"].lower())
            else:
                kind = "agent" if pred.startswith("AGENT") else "chat" if pred.startswith("CHAT") else "inject" if pred.startswith("BLOCK") else "?"
                if split in ("test", "hard"):
                    good = kind == {"plan": "agent", "ask": "agent"}.get(r["intent"], r["intent"])
                else:
                    good, hand = False, hand + 1       # a hand-back is safe but not a correct action
                    continue
            ok += bool(good)
            if not good:
                wrong += 1
                bad.append((r["text"], pred))
        n = len(rows)
        print(f"[{split}] n={n} correct={ok / n:.1%} wrong_action={wrong / n:.1%} handed_back={hand / n:.1%} "
              f"median={statistics.median(lat):.3f}s p95={sorted(lat)[int(.95 * (n - 1))]:.3f}s")
        for t, p in bad[:15 if a.verbose else 6]:
            print(f"   MISS {t!r} -> {p!r}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["train", "eval"])
    ap.add_argument("--base", default="Qwen/Qwen3-0.6B")
    ap.add_argument("--name", default="qwen06")
    ap.add_argument("--epochs", type=int, default=3)
    ap.add_argument("--bs", type=int, default=16)
    ap.add_argument("--micro", type=int, default=4)
    ap.add_argument("--lr", type=float, default=2e-4)
    ap.add_argument("--bits", type=int, default=16, choices=[4, 16])
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    {"train": train, "eval": evaluate}[a.mode](a)
