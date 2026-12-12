"""Install the trained models into Flexie once you have them (from Colab / Drive downloads).

  python -m training.install_models laya       <folder>                      # the downloaded laya-flexie folder
  python -m training.install_models translator <adapter-folder> [--base Qwen/Qwen3-1.7B] [--create]
  python -m training.install_models translator-gguf [file.gguf]     # the Kaggle-built Q4_K_M file (default: download it)

laya        copies the checkpoint to training/out/laya-flexie and checks it has the calibration file the app needs.
translator-gguf  registers a ready GGUF (training/kaggle/make_translator_export.py builds it on Kaggle) with Ollama:
            no merge, little RAM. Without a path it downloads it from the private repo (HF_TOKEN in .env) to E:.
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


def install_translator(adapter: str, base: str, create: bool, quantize: str = "q4_K_M") -> int:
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
    if quantize and quantize.lower() != "none":
        cmd += ["--quantize", quantize]             # ollama quantizes the merged fp16 weights while it imports them (about 3.4 GB -> 1.1 GB)
    if create and shutil.which("ollama"):
        rc = subprocess.call(cmd)
        if rc:
            print("ollama could not import/quantize the safetensors folder; use the llama.cpp route below, or retry with --quantize none")
        else:
            print("registered flexie-translator", f"({quantize})" if quantize else "")
        return rc
    print("register it with:", " ".join(cmd), "\nthen set FLEXIE_TRANSLATOR=on")
    print("If ollama refuses the safetensors folder (architecture not supported), convert it with llama.cpp first:")
    print("  python convert_hf_to_gguf.py", merged, "--outfile", OUT / "translator.gguf", "--outtype q8_0")
    print("  (then ollama create flexie-translator -f <Modelfile> --quantize q4_K_M, or use llama.cpp's llama-quantize for Q4_K_M)")
    print("and change the FROM line of the Modelfile to that .gguf file.")
    return 0


GGUF_REPO, GGUF_FILE = "dhanush006/flexie-train-state", "translator/flexie-translator-q4_k_m.gguf"


def install_translator_gguf(path: str = "") -> int:
    """Register a ready Q4_K_M GGUF as `flexie-translator` (Ollama copies it into its own model folder)."""
    gguf = Path(path) if path else None
    if gguf is None:
        import os

        from dotenv import dotenv_values
        from huggingface_hub import hf_hub_download
        os.environ.setdefault("HF_HOME", str(ROOT.parent / ".hf-cache"))         # never the nearly full C: drive
        tok = (dotenv_values(ROOT / ".env").get("HF_TOKEN") or "").strip() or None
        print("downloading", GGUF_FILE, "(~1.1 GB) ...")
        gguf = Path(hf_hub_download(GGUF_REPO, GGUF_FILE, token=tok, local_dir=str(OUT / "translator-gguf")))
    if not gguf.is_file():
        print("not a file:", gguf)
        return 1
    mf = OUT / "Modelfile.flexie-translator"
    mf.write_text(MODELFILE.format(merged=str(gguf).replace("\\", "/")), encoding="utf-8")
    if not shutil.which("ollama"):
        print("ollama is not on PATH; register it with: ollama create flexie-translator -f", mf)
        return 1
    rc = subprocess.call(["ollama", "create", "flexie-translator", "-f", str(mf)])
    if rc == 0:
        print(f"registered flexie-translator ({gguf.stat().st_size / 2**30:.2f} GB).",
              "Set FLEXIE_TRANSLATOR=auto (or shadow first) in .env.")
    return rc


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("what", choices=["laya", "translator", "translator-gguf"])
    ap.add_argument("path", nargs="?", default="")
    ap.add_argument("--base", default="Qwen/Qwen3-1.7B")
    ap.add_argument("--create", action="store_true")
    ap.add_argument("--quantize", default="q4_K_M", help="ollama quantization for the translator (q4_K_M, q5_K_M, q8_0 or none)")
    a = ap.parse_args()
    if a.what == "translator-gguf":
        return install_translator_gguf(a.path)
    if not a.path:
        ap.error("this mode needs a folder path")
    return install_laya(a.path) if a.what == "laya" else install_translator(a.path, a.base, a.create, a.quantize)


if __name__ == "__main__":
    raise SystemExit(main())
