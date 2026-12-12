"""Build the Qwen translator for Ollama on Kaggle: merge the LoRA adapter, convert to GGUF, quantize to Q4_K_M, upload.

  python -m training.kaggle.make_translator_export      # writes training/kaggle/translator_export_kaggle.ipynb

Why Kaggle: merging needs the 3.4 GB base model in memory (~4-7 GB RAM) and ~7 GB of temporary disk; the laptop has
~3 GB free RAM and a nearly full C: drive. Kaggle does the heavy part; the laptop only downloads the finished
~1.1 GB GGUF file and registers it with Ollama, which takes little memory:

  python -m training.install_models translator-gguf     # download from the private repo to E:, ollama create

The notebook reads the adapter from translator/qwen17_adapter in the private repo and writes
translator/flexie-translator-q4_k_m.gguf back to it. Base model: Qwen/Qwen3-1.7B (Apache-2.0, as the adapter's
adapter_config.json says).
"""
from __future__ import annotations

import json
from pathlib import Path

REPO = "dhanush006/flexie-train-state"
ADAPTER = "translator/qwen17_adapter"
GGUF = "translator/flexie-translator-q4_k_m.gguf"
BASE = "Qwen/Qwen3-1.7B"
NOTEBOOK = Path(__file__).with_name("translator_export_kaggle.ipynb")

C: list[dict] = []


def md(s: str) -> None:
    C.append({"cell_type": "markdown", "metadata": {}, "source": s.strip("\n").splitlines(True)})


def code(s: str) -> None:
    C.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
              "source": s.strip("\n").splitlines(True)})


def build_notebook() -> Path:
    C.clear()
    md(f"""
# Flexie: export the Qwen translator to a small Ollama model (GGUF Q4_K_M)
**Before you run** (right-hand panel): **Internet: On**; **Add-ons > Secrets:** `HF_TOKEN` (read and write access to
`{REPO}`), switched on for this notebook. A GPU is not needed (CPU session is fine). Then **Run All** (~15-25 min:
most of it is building llama.cpp's quantizer and downloading the 3.4 GB base model).
Afterwards, on the laptop: `python -m training.install_models translator-gguf`.
""")
    code("""
import os
import subprocess

from kaggle_secrets import UserSecretsClient

os.environ["HF_TOKEN"] = UserSecretsClient().get_secret("HF_TOKEN")      # never printed
print(subprocess.run(["free", "-g"], capture_output=True, text=True).stdout)
""")
    md("## 1. Tools: transformers + peft, and llama.cpp (converter + quantizer)")
    code("""
!pip -q install "transformers>=4.56" peft accelerate huggingface_hub sentencepiece gguf
!git clone -q --depth 1 https://github.com/ggml-org/llama.cpp /kaggle/working/llama.cpp
!pip -q install -r /kaggle/working/llama.cpp/requirements/requirements-convert_hf_to_gguf.txt
!cmake -S /kaggle/working/llama.cpp -B /kaggle/working/llama.cpp/build -DGGML_CUDA=OFF -DLLAMA_CURL=OFF > /dev/null
!cmake --build /kaggle/working/llama.cpp/build --target llama-quantize -j 4 > /dev/null && echo "llama-quantize built"
""")
    md("## 2. Merge the adapter into the base model")
    code(f"""
import torch
from huggingface_hub import snapshot_download
from peft import PeftModel
from transformers import AutoModelForCausalLM, AutoTokenizer

W = "/kaggle/working"
adapter = snapshot_download("{REPO}", allow_patterns=["{ADAPTER}/*"], token=os.environ["HF_TOKEN"],
                            local_dir=f"{{W}}/dl") + "/{ADAPTER}"
tok = AutoTokenizer.from_pretrained(adapter)
model = AutoModelForCausalLM.from_pretrained("{BASE}", torch_dtype=torch.bfloat16)
model = PeftModel.from_pretrained(model, adapter).merge_and_unload()
model.save_pretrained(f"{{W}}/merged", safe_serialization=True)
tok.save_pretrained(f"{{W}}/merged")
del model
print(sorted(os.listdir(f"{{W}}/merged")))
""")
    md("## 3. Convert to GGUF and quantize to Q4_K_M (~1.1 GB)")
    code("""
!python /kaggle/working/llama.cpp/convert_hf_to_gguf.py /kaggle/working/merged --outtype f16 --outfile /kaggle/working/translator-f16.gguf
!/kaggle/working/llama.cpp/build/bin/llama-quantize /kaggle/working/translator-f16.gguf /kaggle/working/flexie-translator-q4_k_m.gguf Q4_K_M
!ls -la /kaggle/working/*.gguf
""")
    md("## 4. Upload the Q4_K_M file to the private repo")
    code(f"""
from huggingface_hub import HfApi

HfApi(token=os.environ["HF_TOKEN"]).upload_file(path_or_fileobj="/kaggle/working/flexie-translator-q4_k_m.gguf",
                                                path_in_repo="{GGUF}", repo_id="{REPO}",
                                                commit_message="Qwen translator, merged, GGUF Q4_K_M")
print("uploaded {GGUF}")
""")
    nb = {"cells": C, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                   "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}
    NOTEBOOK.write_text(json.dumps(nb, indent=1), encoding="utf-8")
    return NOTEBOOK


if __name__ == "__main__":
    print("notebook:", build_notebook())
