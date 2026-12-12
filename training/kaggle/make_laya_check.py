"""Laya check on Kaggle: calibrate the Kaggle-trained Laya and score it on data it never saw, then sync the results.

  python -m training.kaggle.make_laya_check            # writes training/kaggle/laya_check_kaggle.ipynb
  python -m training.kaggle.make_laya_check --upload   # also uploads the small eval bundle to the private HF repo

Why Kaggle: loading Laya (ModernBERT-large, ~800 MB of weights) needs ~3 GB of free RAM; on the 15 GB laptop with
the usual apps open Windows ran out of paging file. Kaggle has the RAM and a GPU, and the checkpoint is already in
the private repo the training run synced to (training/hf_sync.py).

The notebook:
  1. downloads laya_state/best and eval_bundle/flexie_laya_eval.zip from the repo (token from Kaggle Secrets),
  2. calibrates the auto-decide thresholds on the VALIDATION split (training/laya_eval.py calibrate),
  3. scores the held-out TEST split and the 200 hand-written hard-set phrases (never used for training or tuning),
  4. measures what FLEXIE_LAYA=on would do: how often Laya decides alone, and how often it is wrong when it does,
  5. uploads flexie_calibration.json and the reports to laya_eval/<timestamp>/ in the repo.
Then on the laptop: python -m training.kaggle.make_laya_check --fetch pulls them into training/out/laya-kaggle-best.
"""
from __future__ import annotations

import argparse
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPO = "dhanush006/flexie-train-state"
BUNDLE = ROOT / "training" / "out" / "flexie_laya_eval.zip"
NOTEBOOK = Path(__file__).with_name("laya_check_kaggle.ipynb")
MODEL_DIR = ROOT / "training" / "out" / "laya-kaggle-best"
BUNDLE_FILES = ["training/laya_eval.py", "training/laya_schema.py", "training/data/laya_val.jsonl",
                "training/data/laya_test.jsonl", "evals/__init__.py", "evals/hard_eval_run.py",
                "evals/tasks/hard_eval.jsonl"]
LAYA_VERSION = "0.5.12"

C: list[dict] = []


def md(s: str) -> None:
    C.append({"cell_type": "markdown", "metadata": {}, "source": s.strip("\n").splitlines(True)})


def code(s: str) -> None:
    C.append({"cell_type": "code", "metadata": {}, "execution_count": None, "outputs": [],
              "source": s.strip("\n").splitlines(True)})


def build_notebook() -> Path:
    C.clear()
    md(f"""
# Flexie: check the Kaggle-trained Laya (calibrate + score on unseen data)
**Before you run** (right-hand panel):
1. **Accelerator: GPU T4 x2** (or P100).  2. **Internet: On**.
3. **Add-ons > Secrets:** add `HF_TOKEN` (a *read and write* token for `{REPO}`) and switch it on for this notebook.
Then **Run All** (about 10-20 minutes). The results go back to the private repo; on the laptop run
`python -m training.kaggle.make_laya_check --fetch`.
""")
    code("""
import os
import subprocess

import torch
from kaggle_secrets import UserSecretsClient

os.environ["HF_TOKEN"] = UserSecretsClient().get_secret("HF_TOKEN")      # never printed
print(subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True).stdout)
assert torch.cuda.is_available(), "No GPU: Settings > Accelerator > GPU T4 x2, then restart."
""")
    code(f"""
!pip -q install "laya=={LAYA_VERSION}" huggingface_hub
""")
    md("## 1. Download the checkpoint and the eval bundle")
    code(f"""
import shutil
import zipfile
from pathlib import Path

from huggingface_hub import snapshot_download

W = Path("/kaggle/working")
DL = W / "dl"
FLEX = W / "flexie"
snapshot_download("{REPO}", token=os.environ["HF_TOKEN"], local_dir=str(DL),
                  allow_patterns=["laya_state/best/*", "laya_state/best/encoder/*", "laya_state/best/tokenizer/*",
                                  "eval_bundle/*"])
shutil.rmtree(FLEX, ignore_errors=True)
zipfile.ZipFile(DL / "eval_bundle" / "flexie_laya_eval.zip").extractall(FLEX)
MODEL = FLEX / "training" / "out" / "laya-kaggle-best"
shutil.copytree(DL / "laya_state" / "best", MODEL, ignore=shutil.ignore_patterns("checkpoint_latest"))
print(sorted(p.name for p in MODEL.iterdir()))
os.chdir(FLEX)
""")
    md("## 2. Calibrate the auto-decide thresholds on the VALIDATION split")
    code("""
!python -m training.laya_eval calibrate --model training/out/laya-kaggle-best 2>&1 | tail -3
print(open("training/out/laya-kaggle-best/flexie_calibration.json").read())
""")
    md("## 3. Held-out TEST split, and the 200 hand-written hard-set phrases (never trained or tuned on)")
    code("""
!python -m training.laya_eval test --model training/out/laya-kaggle-best 2>&1 | tail -25 | tee /kaggle/working/laya_test.txt
!python -m evals.hard_eval_run --laya training/out/laya-kaggle-best -v 2>&1 | tail -80 | tee /kaggle/working/laya_hard.txt
""")
    md("## 4. What FLEXIE_LAYA=on would do: how often Laya decides alone, and its error rate when it does")
    code("""
import json
import time

from training.laya_eval import FlexieLaya

fl = FlexieLaya("training/out/laya-kaggle-best")
rows = [json.loads(line) for line in open("evals/tasks/hard_eval.jsonl", encoding="utf-8") if line.strip()]
auto = wrong_auto = acted_wrong = 0
lat = []
for r in rows:
    t = time.perf_counter()
    d = fl.decide(r["text"])
    lat.append(time.perf_counter() - t)
    if d["route"] == "auto":
        auto += 1
        right = d["kind"] == r["kind"] and (r["kind"] != "act" or d["intent"] == r["intent"])
        wrong_auto += not right
        acted_wrong += (d["kind"] == "act" and r["kind"] != "act")
lat.sort()
summary = {"phrases": len(rows), "decided_alone": auto, "decided_alone_pct": round(100 * auto / len(rows), 1),
           "wrong_when_alone": wrong_auto, "wrong_when_alone_pct": round(100 * wrong_auto / max(1, auto), 1),
           "acted_when_it_should_not": acted_wrong, "median_ms": round(1000 * lat[len(lat) // 2], 1),
           "p95_ms": round(1000 * lat[int(0.95 * (len(lat) - 1))], 1)}
print(summary)
json.dump(summary, open("/kaggle/working/laya_auto.json", "w"), indent=2)
""")
    md("## 5. Upload the calibration and the reports to the private repo")
    code(f"""
from huggingface_hub import HfApi

stamp = time.strftime("%Y%m%d-%H%M%S")
api = HfApi(token=os.environ["HF_TOKEN"])
for src, name in [("training/out/laya-kaggle-best/flexie_calibration.json", "flexie_calibration.json"),
                  ("/kaggle/working/laya_test.txt", "laya_test.txt"), ("/kaggle/working/laya_hard.txt", "laya_hard.txt"),
                  ("/kaggle/working/laya_auto.json", "laya_auto.json")]:
    api.upload_file(path_or_fileobj=src, path_in_repo=f"laya_eval/{{stamp}}/{{name}}", repo_id="{REPO}")
print("uploaded to laya_eval/" + stamp)
""")
    nb = {"cells": C, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                   "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}
    NOTEBOOK.write_text(json.dumps(nb, indent=1), encoding="utf-8")
    return NOTEBOOK


def build_bundle() -> Path:
    BUNDLE.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(BUNDLE, "w", zipfile.ZIP_DEFLATED) as z:
        for rel in BUNDLE_FILES:
            z.write(ROOT / rel, rel)
    return BUNDLE


def _token() -> str:
    from dotenv import dotenv_values
    return (dotenv_values(ROOT / ".env").get("HF_TOKEN") or "").strip()


def upload() -> None:
    from huggingface_hub import HfApi
    api = HfApi(token=_token())
    api.upload_file(path_or_fileobj=str(build_bundle()), path_in_repo="eval_bundle/flexie_laya_eval.zip", repo_id=REPO,
                    commit_message="eval bundle for the Laya check notebook")
    print(f"uploaded eval_bundle/flexie_laya_eval.zip to {REPO} (private)")


def fetch() -> int:
    """Pull the newest laya_eval/<stamp>/ results into the local checkpoint folder and print them."""
    from huggingface_hub import HfApi, hf_hub_download
    tok = _token()
    files = [f for f in HfApi(token=tok).list_repo_files(REPO) if f.startswith("laya_eval/")]
    if not files:
        print("no laya_eval results in the repo yet: run training/kaggle/laya_check_kaggle.ipynb on Kaggle first")
        return 1
    stamp = sorted({f.split("/")[1] for f in files})[-1]
    out = MODEL_DIR / "kaggle_eval" / stamp
    out.mkdir(parents=True, exist_ok=True)
    for f in [f for f in files if f.startswith(f"laya_eval/{stamp}/")]:
        p = Path(hf_hub_download(REPO, f, token=tok))
        (out / p.name).write_bytes(p.read_bytes())
    cal = out / "flexie_calibration.json"
    if cal.exists():
        (MODEL_DIR / "flexie_calibration.json").write_bytes(cal.read_bytes())
        print("calibration installed:", cal.read_text())
    for name in ("laya_auto.json", "laya_hard.txt"):
        if (out / name).exists():
            print(f"--- {name}\n" + (out / name).read_text(encoding="utf-8")[-2500:])
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--upload", action="store_true", help="also upload the eval bundle to the private HF repo")
    ap.add_argument("--fetch", action="store_true", help="pull the newest results from the repo")
    a = ap.parse_args(argv)
    if a.fetch:
        return fetch()
    print("notebook:", build_notebook())
    print("bundle:", build_bundle())
    if a.upload:
        upload()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
