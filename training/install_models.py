"""Install the trained models into Flexie once you have them (from Colab / Drive downloads).

  python -m training.install_models laya       <folder>                      # the downloaded laya-flexie folder
  python -m training.install_models translator <adapter-folder> [--base Qwen/Qwen3-1.7B] [--create]

laya        copies the checkpoint to training/out/laya-flexie and checks it has the calibration file the app needs.
translator  merges the LoRA adapter into the base model (run in the training venv), writes an Ollama Modelfile and, with
            --create, registers it as `flexie-translator` (the name core/agent/translator.py looks for).
Afterwards:  FLEXIE_LAYA=shadow (log only) -> check with `python -m evals.shadow_report` -> FLEXIE_LAYA=on; FLEXIE_TRANSLATOR=on.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "training" / "out"
MODELFILE = '''FROM {merged}
TEMPLATE """{{{{ .Prompt }}}}"""
PARAMETER temperature 0
PARAMETER num_predict 40
PARAMETER stop "<|im_end|>"
'''


def install_laya(src: str) -> int:
    s = Path(src)
    if not s.is_dir():
        print("not a folder:", s)
        return 1
    dst = OUT / "laya-flexie"
    if dst.exists():                                    # keep the previous checkpoint as laya-flexie.prev
        prev = dst.with_name("laya-flexie.prev")
        if prev.exists():
            shutil.rmtree(prev)
        dst.rename(prev)
    shutil.copytree(s, dst, ignore=shutil.ignore_patterns("laya-flexie", "checkpoint_latest"))     # skip the duplicate nested copies a Drive download carries
    files = {p.name for p in dst.iterdir()}
    print("installed", dst, "->", sorted(files)[:10])
    if "flexie_calibration.json" not in files:
        print("NOTE: no flexie_calibration.json. Run: .venv-train/Scripts/python -m training.laya_eval calibrate --model", dst)
        print("      (without it the app uses 0.9 thresholds, which are NOT validated)")
    print("next: set FLEXIE_LAYA=shadow, use Flexie for a while, then python -m evals.shadow_report")
    return 0


def install_translator(adapter: str, base: str, create: bool) -> int:
    import torch
    from peft import PeftModel
    from transformers import AutoModelForCausalLM, AutoTokenizer
    a = Path(adapter)
    merged = OUT / "translator-merged"
    tok = AutoTokenizer.from_pretrained(a)
    model = AutoModelForCausalLM.from_pretrained(base, dtype=torch.float16)
    model = PeftModel.from_pretrained(model, a).merge_and_unload()
    merged.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(merged, safe_serialization=True)
    tok.save_pretrained(merged)
    mf = OUT / "Modelfile.flexie-translator"
    mf.write_text(MODELFILE.format(merged=str(merged).replace("\\", "/")), encoding="utf-8")
    print("merged model:", merged, "\nModelfile:", mf)
    cmd = ["ollama", "create", "flexie-translator", "-f", str(mf)]
    if create and shutil.which("ollama"):
        return subprocess.call(cmd)
    print("register it with:", " ".join(cmd), "\nthen set FLEXIE_TRANSLATOR=on")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["laya", "translator"])
    ap.add_argument("path")
    ap.add_argument("--base", default="Qwen/Qwen3-1.7B")
    ap.add_argument("--create", action="store_true")
    a = ap.parse_args()
    return install_laya(a.path) if a.what == "laya" else install_translator(a.path, a.base, a.create)


if __name__ == "__main__":
    raise SystemExit(main())
