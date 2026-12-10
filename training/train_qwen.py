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


def _val_score(model, tok, rows: list[dict]) -> tuple[float, float]:
    """(exact-match accuracy, wrong-action rate) of greedy generations on validation rows. wrong action = it printed CMD: where the
    answer is AGENT / CHAT / BLOCK (it would have acted when it should not)."""
    model.eval()
    model.config.use_cache = True
    ok = bad = 0
    for r in rows:
        pred, _ = _generate(model, tok, r["text"])
        gold = target_of(r)
        ok += pred.strip() == gold
        bad += pred.startswith("CMD:") and not gold.startswith("CMD:")
    model.config.use_cache = False
    model.train()
    return ok / max(1, len(rows)), bad / max(1, len(rows))


def _save_ckpt(model, opt, sched, scaler, state_dir: Path, st: dict) -> None:
    """Atomic: write to ckpt.tmp, then swap into ckpt (a disconnect mid-save never leaves a broken checkpoint)."""
    import shutil

    import torch
    tmp, final = state_dir / "ckpt.tmp", state_dir / "ckpt"
    shutil.rmtree(tmp, ignore_errors=True)
    model.save_pretrained(tmp)
    torch.save({"opt": opt.state_dict(), "sched": sched.state_dict(), "scaler": scaler.state_dict()}, tmp / "train_state.pt")
    shutil.rmtree(final, ignore_errors=True)
    tmp.rename(final)
    (state_dir / "state.json").write_text(json.dumps(st, indent=1), encoding="utf-8")
    from training import hf_sync
    hf_sync.push(state_dir, "qwen_state")


def _ignore_old_torchao() -> None:
    """Kaggle/Colab images ship torchao 0.10; peft >= 0.17 raises ImportError on it while wrapping ANY Linear layer
    (lora/torchao.py dispatch). Plain LoRA never needs torchao, so tell peft it isn't there."""
    try:
        from importlib.metadata import version
        major, minor = (int(x) for x in version("torchao").split(".")[:2])
    except Exception:  # noqa: BLE001  (not installed / odd version string)
        return
    if (major, minor) > (0, 16):
        return
    import peft.import_utils as iu
    iu.is_torchao_available = lambda: False
    try:
        import peft.tuners.lora.torchao as lt
        lt.is_torchao_available = lambda: False
    except Exception:  # noqa: BLE001
        pass
    print(f"[train_qwen] ignoring torchao {major}.{minor} (too old for peft, not needed for LoRA)")


def train(a) -> None:
    import torch as _t
    if not _t.cuda.is_available():
        raise SystemExit("No GPU found: in Colab choose Runtime > Change runtime type > T4 GPU, then run this cell again "
                         "(progress on Drive is kept).")
    import shutil

    import torch
    _ignore_old_torchao()
    from peft import LoraConfig, get_peft_model, prepare_model_for_kbit_training, set_peft_model_state_dict
    from safetensors.torch import load_file
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    state_dir = Path(a.state_dir) if a.state_dir else None
    st = {"epoch": 0, "step_in_epoch": 0, "best": -1.0, "best_epoch": 0, "stale": 0, "done": False, "history": []}
    if state_dir:
        state_dir.mkdir(parents=True, exist_ok=True)
        from training import hf_sync
        hf_sync.pull(state_dir, "qwen_state", "state.json")       # a new session continues where the last one stopped
        if (state_dir / "state.json").exists():
            st.update(json.loads((state_dir / "state.json").read_text(encoding="utf-8")))
    out = OUT / a.name
    tok = AutoTokenizer.from_pretrained(a.base)
    if st["done"] and (state_dir / "best").exists():                  # frozen: the best epoch was already found, never train again
        shutil.rmtree(out, ignore_errors=True)
        shutil.copytree(state_dir / "best", out)
        tok.save_pretrained(out)
        print(f"FROZEN: best epoch {st['best_epoch']} (score {st['best']:.4f}) restored to {out}; nothing to train.", flush=True)
        return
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
    val_rows = load("val")
    random.Random(5).shuffle(val_rows)
    val_rows = val_rows[: a.val_n]
    opt = torch.optim.AdamW([p for p in model.parameters() if p.requires_grad], lr=a.lr, weight_decay=0.0)
    steps_per_epoch = len(rows) // a.bs
    steps_total = a.epochs * steps_per_epoch
    sched = torch.optim.lr_scheduler.OneCycleLR(opt, max_lr=a.lr, total_steps=max(1, steps_total), pct_start=0.1)
    scaler = torch.amp.GradScaler("cuda")
    if state_dir and (state_dir / "ckpt" / "adapter_model.safetensors").exists():
        set_peft_model_state_dict(model, load_file(str(state_dir / "ckpt" / "adapter_model.safetensors")))
        ts = torch.load(state_dir / "ckpt" / "train_state.pt", map_location="cuda")
        opt.load_state_dict(ts["opt"]), sched.load_state_dict(ts["sched"]), scaler.load_state_dict(ts["scaler"])
        print(f"RESUMED at epoch {st['epoch'] + 1}, step {st['step_in_epoch']} (best so far: epoch {st['best_epoch']} score {st['best']:.4f})", flush=True)
    model.train()
    model.config.use_cache = False
    t0 = time.time()
    for ep in range(st["epoch"], a.epochs):
        order = rows[:]
        random.Random(1000 + ep).shuffle(order)                     # the same order every time, so a resume continues the same epoch
        start = st["step_in_epoch"] if ep == st["epoch"] else 0
        for bi in range(start, steps_per_epoch):
            batch = order[bi * a.bs:(bi + 1) * a.bs]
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
            if (bi + 1) % 20 == 0:
                print(f"epoch {ep + 1} step {bi + 1}/{steps_per_epoch} loss {loss.item() * len(batch) / micro:.4f} {time.time() - t0:.0f}s", flush=True)
            if state_dir and a.ckpt_every and (bi + 1) % a.ckpt_every == 0 and bi + 1 < steps_per_epoch:
                st.update(epoch=ep, step_in_epoch=bi + 1)
                _save_ckpt(model, opt, sched, scaler, state_dir, st)
        # ---- end of epoch: score on validation, keep the best, stop when it stops improving
        acc, wrong = _val_score(model, tok, val_rows)
        score = acc - 2 * wrong
        improved = score > st["best"] + 1e-4
        st["history"].append({"epoch": ep + 1, "exact": round(acc, 4), "wrong_action": round(wrong, 4), "score": round(score, 4)})
        print(f"[val] epoch {ep + 1}: exact={acc:.1%} wrong_action={wrong:.1%} score={score:.4f} {'NEW BEST' if improved else ''}", flush=True)
        if improved:
            st.update(best=score, best_epoch=ep + 1, stale=0)
            if state_dir:
                shutil.rmtree(state_dir / "best", ignore_errors=True)
                model.save_pretrained(state_dir / "best")
            else:
                shutil.rmtree(out, ignore_errors=True)
                model.save_pretrained(out)
        else:
            st["stale"] += 1
        st.update(epoch=ep + 1, step_in_epoch=0)
        if st["stale"] >= a.patience or ep + 1 >= a.epochs:
            st["done"] = True
            if state_dir:
                _save_ckpt(model, opt, sched, scaler, state_dir, st)
            break
        if state_dir:
            _save_ckpt(model, opt, sched, scaler, state_dir, st)
    out.mkdir(parents=True, exist_ok=True)
    if state_dir and (state_dir / "best").exists():
        shutil.rmtree(out, ignore_errors=True)
        shutil.copytree(state_dir / "best", out)
    elif not (out / "adapter_model.safetensors").exists():
        model.save_pretrained(out)
    tok.save_pretrained(out)
    print(f"saved best epoch {st['best_epoch']} (score {st['best']:.4f}) to {out}; FROZEN: a restart will not train again.", flush=True)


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
    ap.add_argument("--state-dir", default=None, help="folder (e.g. on Google Drive) holding checkpoints; a restart resumes from it")
    ap.add_argument("--patience", type=int, default=1, help="stop and freeze after this many epochs without a better validation score")
    ap.add_argument("--val-n", type=int, default=300, help="validation rows used to score each epoch")
    ap.add_argument("--ckpt-every", type=int, default=200, help="save a resumable checkpoint every N steps (0 = only at epoch end)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    {"train": train, "eval": evaluate}[a.mode](a)
