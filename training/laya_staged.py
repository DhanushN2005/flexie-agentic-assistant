"""Resumable Laya fine-tune that FREEZES the best epoch.

  python -m training.laya_staged --state /content/drive/MyDrive/flexie_out/laya_state --out training/out/laya-flexie

laya.train_cli has no resume, so one run = N stages of ONE epoch each; stage k starts from the saved model of stage k-1.
After every stage the model is scored on the VALIDATION split (never test). The best stage is copied to <state>/best.
Training stops when `--patience` stages in a row fail to improve, or at `--max-stages`, then <state>/done.json is written and
the best model is restored to --out. Re-running (after a disconnect, or on purpose) never repeats finished work:
  * a finished stage is skipped, an interrupted stage is redone from the last finished one,
  * once done.json exists, nothing is trained: the frozen best model is just copied back to --out.
Delete the state folder to start from scratch.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def val_score(res: dict) -> float:
    """One number: higher is better. Acting when it should not, and blocking harmless requests, are punished hard."""
    return (res["kind_accuracy"] + res["act_end_to_end"] + res["block_recall"]
            - 5 * res["acted_when_it_should_not"] - 2 * res["false_block"])


def _read(p: Path, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _write(p: Path, obj) -> None:
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, indent=1), encoding="utf-8")
    tmp.replace(p)


def _atomic_copy(src: Path, dst: Path) -> None:
    """Copy into dst.tmp, then swap: a disconnect mid-copy never leaves a half-written best/last."""
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(src, tmp)
    shutil.rmtree(dst, ignore_errors=True)
    tmp.rename(dst)


def run(a) -> dict:
    state, out = Path(a.state), Path(a.out)
    state.mkdir(parents=True, exist_ok=True)
    from training import hf_sync
    hf_sync.pull(state, "laya_state", "log.json")             # a new session continues where the last one stopped
    done = _read(state / "done.json", None)
    if done and (state / "best").exists():
        _atomic_copy(state / "best", out)
        print(f"FROZEN: best stage {done['best_stage']} (val score {done['best_score']:.4f}) restored to {out}. Nothing to train.", flush=True)
        return done
    log = _read(state / "log.json", {"stages": [], "best_stage": 0, "best_score": -9.0, "stale": 0})
    from training.laya_eval import report
    t0 = time.time()
    while len(log["stages"]) < a.max_stages and log["stale"] < a.patience:
        k = len(log["stages"]) + 1
        base = str(state / "last") if log["stages"] else a.base
        work = state / "work"
        shutil.rmtree(work, ignore_errors=True)
        decay = a.lr_decay ** (k - 1)                                     # each stage restarts the optimiser, so lower the rate as we go
        cmd = [sys.executable, "-m", "laya.train_cli", "--data", a.data, "--eval", a.eval, "--out", str(work), "--base", base,
               "--epochs", "1", "--micro-batch", str(a.micro_batch), "--grad-accum", str(a.grad_accum),
               "--encoder-lr", f"{a.encoder_lr * decay:g}", "--head-lr", f"{a.head_lr * decay:g}", "--target-error", str(a.target_error),
               "--seed", str(a.seed + k), *a.extra]
        print(f"\n=== stage {k}/{a.max_stages} (lr x{decay:.2f}) from {base} ===", flush=True)
        subprocess.run(cmd, check=True)
        res = report(str(work), device=a.device, split="val")
        score = val_score(res)
        improved = score > log["best_score"] + 1e-4
        log["stages"].append({"stage": k, "score": round(score, 4), **{m: round(res[m], 4) for m in (
            "kind_accuracy", "act_end_to_end", "block_recall", "acted_when_it_should_not", "false_block")}})
        _atomic_copy(work, state / "last")
        if improved:
            _atomic_copy(work, state / "best")
            log.update(best_stage=k, best_score=score, stale=0)
        else:
            log["stale"] += 1
        shutil.rmtree(work, ignore_errors=True)
        _write(state / "log.json", log)                                  # written last: a stage counts only once it is fully saved
        hf_sync.push(state, "laya_state")
        verdict = "NEW BEST" if improved else f"no gain ({log['stale']}/{a.patience})"
        print(f"[stage {k}] val score {score:.4f} {verdict}  {time.time() - t0:.0f}s", flush=True)
    done = {"best_stage": log["best_stage"], "best_score": log["best_score"], "stages_run": len(log["stages"]), "history": log["stages"]}
    _write(state / "done.json", done)
    hf_sync.push(state, "laya_state")
    _atomic_copy(state / "best", out)
    print(f"\nDONE. Best stage {log['best_stage']} (val score {log['best_score']:.4f}) is frozen in {state / 'best'} and copied to {out}.", flush=True)
    return done


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True, help="folder that survives a restart (Google Drive)")
    ap.add_argument("--out", default="training/out/laya-flexie")
    ap.add_argument("--base", default="convaiinnovations/laya")
    ap.add_argument("--data", default="training/data/laya_train.jsonl")
    ap.add_argument("--eval", default="training/data/laya_val.jsonl")
    ap.add_argument("--max-stages", type=int, default=6)
    ap.add_argument("--patience", type=int, default=2)
    ap.add_argument("--micro-batch", type=int, default=8)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--encoder-lr", type=float, default=2e-5)
    ap.add_argument("--head-lr", type=float, default=3e-4)
    ap.add_argument("--lr-decay", type=float, default=0.8)
    ap.add_argument("--target-error", type=float, default=0.01)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--device", default=None)
    ap.add_argument("extra", nargs="*", help="extra args passed to laya.train_cli")
    args = ap.parse_args()
    if not args.device:                              # fail fast: ModernBERT-large on a CPU takes many hours, never minutes
        try:
            import torch
            if not torch.cuda.is_available() and not os.environ.get("FLEXIE_ALLOW_CPU"):
                sys.exit("No GPU found: this would run on the CPU and take many hours. In Colab choose "
                         "Runtime > Change runtime type > T4 GPU, then run this cell again (your progress on Drive is kept). "
                         "Set FLEXIE_ALLOW_CPU=1 to override.")
        except ImportError:
            pass
    run(args)


if __name__ == "__main__":
    main()
