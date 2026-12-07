#!/usr/bin/env bash
# Wait for dataset generation to finish, split, train, evaluate. Logs to .tmp_audit/train_*.txt
cd "$(dirname "$0")/.."
while pgrep -f "training.make_dataset" >/dev/null 2>&1 || tasklist 2>/dev/null | grep -qi "make_dataset"; do sleep 20; done
# resume paraphrasing if it died on a rate limit
for i in 1 2 3; do
  n=$(wc -l < training/data/paraphrased.jsonl); c=$(wc -l < training/data/canonical.jsonl)
  [ "$n" -ge "$c" ] && break
  python -m training.make_dataset paraphrase >> .tmp_audit/ds_para3.txt 2>&1
done
python -m training.make_dataset split > .tmp_audit/ds_split.txt 2>&1
.venv-train/Scripts/python -m training.train_qwen train --base Qwen/Qwen3-0.6B --name qwen06 --epochs 3 > .tmp_audit/train_qwen06.txt 2>&1
.venv-train/Scripts/python -m training.train_qwen eval --base Qwen/Qwen3-0.6B --name qwen06 -v > .tmp_audit/eval_qwen06.txt 2>&1
echo DONE >> .tmp_audit/eval_qwen06.txt
