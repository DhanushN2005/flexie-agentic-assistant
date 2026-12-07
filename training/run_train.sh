#!/usr/bin/env bash
# Full pipeline, sequential on the GPU. Logs in .tmp_audit/.
cd "$(dirname "$0")/.."
export PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True
PY=.venv-train/Scripts/python
# 1. wait for the extra data generator to print its last class
until grep -q "^chat " .tmp_audit/ds_extra3.txt 2>/dev/null; do sleep 15; done
python -m training.make_dataset split > .tmp_audit/ds_split.txt 2>&1
python -m training.laya_data > .tmp_audit/laya_data.txt 2>&1
# 2. Qwen translator (LoRA)
$PY -m training.train_qwen train --base Qwen/Qwen3-0.6B --name qwen06 --epochs 3 --bs 16 --micro 4 > .tmp_audit/train_qwen06.txt 2>&1
$PY -m training.train_qwen eval --base Qwen/Qwen3-0.6B --name qwen06 -v > .tmp_audit/eval_qwen06.txt 2>&1
# 3. Laya decision head (encoder frozen, calibrated on validation)
$PY -m laya.train_cli --data training/data/laya_train.jsonl --eval training/data/laya_val.jsonl --out training/out/laya-flexie \
    --base convaiinnovations/laya --freeze-encoder --epochs 6 --micro-batch 8 --grad-accum 4 --head-lr 3e-4 --target-error 0.01 \
    > .tmp_audit/train_laya.txt 2>&1
$PY -m training.laya_eval calibrate --model training/out/laya-flexie > .tmp_audit/laya_cal.txt 2>&1
$PY -m training.laya_eval test --model training/out/laya-flexie -v > .tmp_audit/eval_laya.txt 2>&1
echo DONE > .tmp_audit/pipeline_done.txt
