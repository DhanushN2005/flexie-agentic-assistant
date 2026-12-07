"""Generate the translator's outputs for the three eval sets and save them (no router needed, so it runs on Colab).

  python -m training.qwen_predict --base Qwen/Qwen3-1.7B --name qwen17          -> training/out/qwen17_predictions.json
Score them on the laptop (needs the Flexie router):  python -m training.qwen_score training/out/qwen17_predictions.json
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import training.train_qwen as tq
from training.train_qwen import OUT, _generate, load

ROOT = Path(__file__).resolve().parents[1]


def rows_for(split: str) -> list[dict]:
    if split == "paraphrase":
        ev = ROOT / "evals" / "tasks" / "paraphrase.jsonl"
        return [dict(text=j["query"], accept=j["expected"].split("|"), intent="", command="")
                for j in map(json.loads, ev.read_text(encoding="utf-8").splitlines()) if j["expected"] != "control"]
    if split == "hard":
        ev = ROOT / "evals" / "tasks" / "hard_eval.jsonl"
        tomap = {"chat": "chat", "ask": "ask", "plan": "plan", "block": "inject"}
        out = []
        for j in map(json.loads, ev.read_text(encoding="utf-8").splitlines()):
            lab = j["intent"] if j["kind"] == "act" else tomap[j["kind"]]
            out.append(dict(text=j["text"], intent=lab, command="", accept=[lab]))
        return out
    return [dict(text=r["text"], intent=r["intent"], command=r["command"], accept=[r["intent"]]) for r in load("test")]


def main() -> None:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="Qwen/Qwen3-1.7B")
    ap.add_argument("--name", default="qwen17")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--data", default="", help="folder with test.jsonl (default training/data; use training/data_clean for the cleaned splits)")
    a = ap.parse_args()
    if a.data:
        tq.DATA = Path(a.data)
    tok = AutoTokenizer.from_pretrained(OUT / a.name)
    model = AutoModelForCausalLM.from_pretrained(a.base, dtype=torch.float16, device_map={"": 0})
    model = PeftModel.from_pretrained(model, OUT / a.name).merge_and_unload().eval()
    _generate(model, tok, "warm up")
    result = {"base": a.base, "name": a.name, "device": torch.cuda.get_device_name(0), "splits": {}}
    for split in ("test", "hard", "paraphrase"):
        rows = rows_for(split)[: a.limit or None]
        for r in rows:
            r["pred"], r["sec"] = _generate(model, tok, r["text"])
        result["splits"][split] = rows
        print(split, len(rows), f"median {sorted(r['sec'] for r in rows)[len(rows) // 2]:.3f}s", flush=True)
    path = OUT / f"{a.name}_predictions.json"
    path.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
    print("saved", path)


if __name__ == "__main__":
    main()
