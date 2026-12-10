"""Writes training/colab/flexie_finetune.ipynb (run once; the notebook is what you upload to Colab)."""
import json
from pathlib import Path

C = []
def md(s): C.append({"cell_type": "markdown", "metadata": {}, "source": s.strip("\n").splitlines(True)})
def code(s): C.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": s.strip("\n").splitlines(True)})

md("""
# Flexie fine-tune on Colab: Laya (decision layer) + Qwen3-1.7B (translator)
Runtime > Change runtime type > **T4 GPU** (free) or better (A100/L4 is faster). Run the cells top to bottom.
Only synthetic training phrases are uploaded. Outputs are saved to your Google Drive so a disconnect does not lose them.
""")
code("""
!nvidia-smi
import torch; print(torch.__version__, torch.cuda.is_available())
""")
md("## 1. Install")
code("""
!pip -q install "transformers>=4.56" peft accelerate bitsandbytes laya huggingface_hub
""")
md("## 2. Data: upload `flexie_colab_bundle.zip` (built locally with `python -m training.colab.build_bundle`)")
code("""
from google.colab import files, drive
drive.mount('/content/drive')
import os, zipfile
os.makedirs('/content/flexie', exist_ok=True)
%cd /content/flexie
up = files.upload()                       # choose flexie_colab_bundle.zip
zipfile.ZipFile(next(iter(up))).extractall('.')
!ls training training/data evals/tasks
!wc -l training/data/*.jsonl
""")
md("""
## 3. Laya: full encoder fine-tune, RESUMABLE and it FREEZES the best epoch
Trains one epoch at a time and scores each on the validation split. The best epoch is saved on your Drive (`flexie_out/laya_state/best`).
It stops by itself when two epochs in a row do not improve, and then it is FROZEN: if the runtime disconnects or you run this cell
again, it continues from the last finished epoch, and once finished it only restores the best model without training.
To retrain from scratch, delete the `flexie_out/laya_state` folder on Drive.
""")
code("""
OUT = '/content/drive/MyDrive/flexie_out'; os.makedirs(OUT, exist_ok=True)
!python -m training.laya_staged --state {OUT}/laya_state --out training/out/laya-flexie --max-stages 6 --patience 2
""")
code("""
!python -m training.laya_eval calibrate --model training/out/laya-flexie
!python -m training.laya_eval test --model training/out/laya-flexie -v
!rm -rf {OUT}/laya-flexie && cp -r training/out/laya-flexie {OUT}/laya-flexie
""")
md("""
Read the `[test]` line: kind_accuracy >= 0.95, acted_when_it_should_not <= 0.01, block_recall >= 0.98, false_block <= 0.01,
median_ms well under 1000. If it is short, send me the output.
""")
md("""
## 4. Qwen3-1.7B translator (LoRA), RESUMABLE and it FREEZES the best epoch
Checkpoints go to Drive every 200 steps and after every epoch. A restart resumes the same epoch where it stopped. The best epoch
(validation exact match, penalising CMD where it should not act) is kept; it stops after one epoch without improvement and is then
FROZEN: running the cell again just restores the best adapter. To retrain from scratch, delete `flexie_out/qwen_state`.
""")
code("""
!PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True python -m training.train_qwen train \
    --base Qwen/Qwen3-1.7B --name qwen17 --epochs 3 --bs 16 --micro 8 --state-dir {OUT}/qwen_state --patience 1
!rm -rf {OUT}/qwen17 && cp -r training/out/qwen17 {OUT}/qwen17
""")
md("""
If you see CUDA out of memory, use `--micro 4` (or `--bits 4`). Evaluate the adapter on your laptop afterwards
(it needs the Flexie router): copy `qwen17` into `training/out/` and run
`.venv-train/Scripts/python -m training.train_qwen eval --base Qwen/Qwen3-1.7B --name qwen17 -v`.
""")
md("## 4b. Qwen predictions (the router scoring happens on your laptop)")
code("""
%%writefile training/qwen_predict.py
""" + open("training/qwen_predict.py", encoding="utf-8").read() + """
""")
code("""
!python -m training.qwen_predict --base Qwen/Qwen3-1.7B --name qwen17
!cp training/out/qwen17_predictions.json {OUT}/
from google.colab import files; files.download('training/out/qwen17_predictions.json')
""")
md("Score on the laptop: `.venv-train/Scripts/python -m training.qwen_score qwen17_predictions.json -v`")
md("## 5. Optional: publish to Hugging Face (add an `HF_TOKEN` secret in Colab: key icon, left bar)")
code("""
from google.colab import userdata
from huggingface_hub import HfApi, login
login(userdata.get('HF_TOKEN'))
api = HfApi()
USER = api.whoami()['name']
for local, name in [('training/out/laya-flexie', 'flexie-laya-decision'), ('training/out/qwen17', 'flexie-translator-qwen3-1.7b-lora')]:
    api.create_repo(f'{USER}/{name}', private=True, exist_ok=True)     # private until you have written the model card
    api.upload_folder(folder_path=local, repo_id=f'{USER}/{name}')
print('uploaded as private repos; review, add a model card with the measured numbers, then make public')
""")
nb = {"cells": C, "metadata": {"accelerator": "GPU", "colab": {"provenance": []}, "kernelspec": {"name": "python3", "display_name": "Python 3"}}, "nbformat": 4, "nbformat_minor": 5}
p = Path(__file__).with_name("flexie_finetune.ipynb")
p.write_text(json.dumps(nb, indent=1), encoding="utf-8")
print(p)
