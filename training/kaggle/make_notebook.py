"""Writes training/kaggle/flexie_finetune_kaggle.ipynb: the same two trainings as the Colab notebook, for Kaggle."""
import json
from pathlib import Path

C = []
def md(s): C.append({"cell_type": "markdown", "metadata": {}, "source": s.strip("\n").splitlines(True)})
def code(s): C.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [], "source": s.strip("\n").splitlines(True)})

md("""
# Flexie fine-tune on Kaggle: Laya (decision layer) + Qwen3-1.7B (translator)
**Before you run** (right-hand Settings panel):
1. **Accelerator: GPU T4 x2** (or P100). Training uses one GPU, so either is fine.
2. **Internet: On** (needs a phone-verified account; used for pip and the model downloads).
3. **Add data:** upload `flexie_colab_bundle.zip` as a *private Dataset* named `flexie-bundle` (Add Input > Upload), then add it to this notebook.
4. **To keep progress between sessions:** run with **Save Version > Save & Run All (Commit)**. It runs in the background, survives closing the
   browser, and its output (`flexie_out`) is saved. To CONTINUE later, add that notebook's previous output as an input; cell 3 copies it back
   and training resumes at the last finished epoch.
Sessions are limited (12 h) and GPU time is about 30 h per week.
""")
code("""
import subprocess

import torch

print(subprocess.run(['nvidia-smi', '-L'], capture_output=True, text=True).stdout)
assert torch.cuda.is_available(), "No GPU: open Settings on the right and set Accelerator to GPU T4 x2, then restart the session."
print(torch.__version__, torch.cuda.get_device_name(0))
""")
md("## 1. Install")
code("""
!pip -q install "transformers>=4.56" peft accelerate bitsandbytes laya huggingface_hub
# Kaggle ships torchao 0.10, which new peft refuses ("only versions above 0.16.0"); LoRA here doesn't use it.
!pip -q uninstall -y torchao
""")
md("## 2. Data: unpack the bundle dataset, restore earlier progress if there is any")
code("""
import glob
import os
import shutil
import zipfile

ROOT = '/kaggle/temp/flexie' if os.path.isdir('/kaggle/temp') else '/tmp/flexie'   # not part of the saved output
os.makedirs(ROOT, exist_ok=True)
zips = glob.glob('/kaggle/input/**/flexie_colab_bundle.zip', recursive=True)
if zips:                                              # the dataset kept the zip as it is
    zipfile.ZipFile(zips[0]).extractall(ROOT)
else:                                                 # Kaggle unpacked the zip: the dataset folder already holds training/ and evals/
    tops = [os.path.dirname(os.path.dirname(p)) for p in glob.glob('/kaggle/input/**/training/data', recursive=True)]
    assert tops, "Add the flexie-bundle dataset via Add Input (it must contain the training/ folder or flexie_colab_bundle.zip)."
    shutil.copytree(tops[0], ROOT, dirs_exist_ok=True)
    print('copied the bundle from', tops[0])
os.chdir(ROOT)
OUT = '/kaggle/working/flexie_out'
os.makedirs(OUT, exist_ok=True)
# progress from an earlier committed run of this notebook (added as an input) is copied back so training resumes
for prev in glob.glob('/kaggle/input/*/flexie_out') + glob.glob('/kaggle/input/*/*/flexie_out') + glob.glob('/kaggle/input/*/*/*/flexie_out'):
    shutil.copytree(prev, OUT, dirs_exist_ok=True)
    print('restored earlier progress from', prev)
!ls training training/data evals/tasks
!wc -l training/data/*.jsonl
print(os.listdir(OUT))
""")
md("""
## 2b. Never lose progress: save every finished epoch to a PRIVATE Hugging Face repo
Kaggle deletes `/kaggle/working` when a session dies. With this cell on, every finished Laya stage and every Qwen
checkpoint is also uploaded to `<your-hf-name>/flexie-train-state` (private). A NEW session (even days later) pulls it
back and continues exactly where it stopped; a finished run is FROZEN and only restored.

One-time setup: huggingface.co > Settings > Access Tokens > **New token, type Write**. In Kaggle: **Add-ons > Secrets >
Add secret**, label `HF_TOKEN`, paste the token, and tick it for this notebook.
""")
code("""
import os

try:
    from kaggle_secrets import UserSecretsClient
    os.environ['HF_TOKEN'] = UserSecretsClient().get_secret('HF_TOKEN')
    from huggingface_hub import HfApi
    _user = HfApi(token=os.environ['HF_TOKEN']).whoami()['name']
    os.environ['FLEXIE_HF_STATE_REPO'] = f'{_user}/flexie-train-state'
    HfApi(token=os.environ['HF_TOKEN']).create_repo(os.environ['FLEXIE_HF_STATE_REPO'], private=True, exist_ok=True)
    print('progress will be saved to (private):', os.environ['FLEXIE_HF_STATE_REPO'])
except Exception as e:
    print('WARNING: no HF_TOKEN secret, progress lives only in /kaggle/working and is lost if the session dies.', e)
""")
md("""
## 3. Laya: full encoder fine-tune, RESUMABLE and it FREEZES the best epoch
One epoch per stage, scored on the validation split; the best is saved in `flexie_out/laya_state/best`. It stops when two epochs in a row
do not improve, and is then FROZEN: re-running (or resuming from a saved version) only restores the best model.
""")
code("""
!python -m training.laya_staged --state {OUT}/laya_state --out {OUT}/laya-flexie --max-stages 6 --patience 2
""")
code("""
# the model is already in /kaggle/working/flexie_out/laya-flexie (saved output); calibrate and test it there
!python -m training.laya_eval calibrate --model {OUT}/laya-flexie
!python -m training.laya_eval test --model {OUT}/laya-flexie -v
!ls -la {OUT}/laya-flexie && du -sh {OUT}/*
""")
md("""
Read the `[test]` line: kind_accuracy >= 0.95, acted_when_it_should_not <= 0.01, block_recall >= 0.98, false_block <= 0.01,
median_ms well under 1000. Send me that output.
""")
md("""
## 4. Qwen3-1.7B translator (LoRA), RESUMABLE and it FREEZES the best epoch
Checkpoints every 200 steps and after every epoch in `flexie_out/qwen_state`. If CUDA runs out of memory, use `--micro 4` (or `--bits 4`).
""")
code("""
!PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True python -m training.train_qwen train \
    --base Qwen/Qwen3-1.7B --name qwen17 --epochs 3 --bs 16 --micro 8 --state-dir {OUT}/qwen_state --patience 1
!rm -rf {OUT}/qwen17 && cp -r training/out/qwen17 {OUT}/qwen17
""")
md("## 4b. Qwen predictions (the router scoring happens on your laptop)")
code("""
%%writefile training/qwen_predict.py
""" + open("training/qwen_predict.py", encoding="utf-8").read() + """
""")
code("""
!python -m training.qwen_predict --base Qwen/Qwen3-1.7B --name qwen17
!cp training/out/qwen17_predictions.json {OUT}/
""")
md("""
## 5. Get the results (also saved in your private HF repo `flexie-train-state`)
Open the notebook's **Output** tab (after a committed run) or the file browser at `/kaggle/working/flexie_out`, and download
`laya-flexie/`, `qwen17/` and `qwen17_predictions.json` (or the zip made below). Score on the laptop:
`.venv-train/Scripts/python -m training.qwen_score qwen17_predictions.json -v`. Keep `laya_state/` and `qwen_state/` only if you want to resume.
""")
code("""
!cd /kaggle/working && rm -f flexie_results.zip && zip -qr flexie_results.zip flexie_out/laya-flexie flexie_out/qwen17 flexie_out/qwen17_predictions.json && ls -la flexie_results.zip
""")
nb = {"cells": C, "metadata": {"kernelspec": {"name": "python3", "display_name": "Python 3", "language": "python"},
                               "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}
p = Path(__file__).with_name("flexie_finetune_kaggle.ipynb")
p.write_text(json.dumps(nb, indent=1), encoding="utf-8")
print(p)
