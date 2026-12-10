"""Pack what Colab needs into training/out/flexie_colab_bundle.zip (code + synthetic splits + the two hand-written test sets).

  python -m training.colab.build_bundle
"""
from __future__ import annotations

import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = [
    "training/train_qwen.py", "training/laya_staged.py", "training/hf_sync.py", "training/qwen_predict.py", "training/laya_eval.py", "training/laya_schema.py", "training/laya_data.py",
    "evals/tasks/hard_eval.jsonl", "evals/tasks/paraphrase.jsonl",
]


def main() -> None:
    out = ROOT / "training" / "out" / "flexie_colab_bundle.zip"
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in FILES:
            z.write(ROOT / f, f)
        for n in ("train", "val", "test", "laya_train", "laya_val", "laya_test"):      # cleaned splits (python -m training.clean_data)
            z.write(ROOT / "training" / "data_clean" / f"{n}.jsonl", f"training/data/{n}.jsonl")
    print(out, f"{out.stat().st_size / 1e6:.1f} MB,", len(FILES) + 6, "files")


if __name__ == "__main__":
    main()
