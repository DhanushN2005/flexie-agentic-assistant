"""Mirror a training-state folder to a PRIVATE Hugging Face repo, so a run survives a dead session.

Kaggle wipes /kaggle/working when an interactive session ends, and Colab loses everything but Drive. With
FLEXIE_HF_STATE_REPO set (e.g. "your-name/flexie-train-state") and a write token in HF_TOKEN:

* ``pull(state_dir, sub)`` at start: if the local state folder is empty, download ``<sub>/`` from the repo into it;
* ``push(state_dir, sub)`` after every finished stage / checkpoint: upload the folder (unchanged files are skipped
  by the Hub, so only new weights travel).

Without the variable both are no-ops. Every failure is logged and swallowed: syncing must never stop training.
The repo is created private; it only holds model weights and progress logs, never data or keys.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

ENV_REPO = "FLEXIE_HF_STATE_REPO"
_SKIP = ["work/*", "*.tmp", "*.tmp/*", "**/*.tmp/*", "ckpt.tmp/*"]


def repo() -> str:
    return os.environ.get(ENV_REPO, "").strip()


def _api():
    from huggingface_hub import HfApi
    return HfApi(token=os.environ.get("HF_TOKEN") or None)


def _log(msg: str) -> None:
    print(f"[hf-sync] {msg}", file=sys.stderr, flush=True)


def ensure_repo() -> bool:
    if not repo():
        return False
    try:
        _api().create_repo(repo(), private=True, exist_ok=True)
        return True
    except Exception as e:  # noqa: BLE001
        _log(f"could not create/find {repo()}: {e}")
        return False


def pull(state_dir, sub: str, marker: str) -> bool:
    """Restore ``<sub>/`` into state_dir when the local copy has no ``marker`` file (e.g. log.json / state.json)."""
    state_dir = Path(state_dir)
    if not repo() or (state_dir / marker).exists():
        return False
    try:
        from huggingface_hub import snapshot_download
        tmp = Path(tempfile.mkdtemp(prefix="flexie_pull_"))
        snapshot_download(repo_id=repo(), allow_patterns=[f"{sub}/*", f"{sub}/**"], local_dir=str(tmp),
                          token=os.environ.get("HF_TOKEN") or None)
        src = tmp / sub
        if not (src / marker).exists():
            _log(f"no saved {sub} progress in {repo()} yet; starting fresh")
            shutil.rmtree(tmp, ignore_errors=True)
            return False
        state_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(src, state_dir, dirs_exist_ok=True)
        shutil.rmtree(tmp, ignore_errors=True)
        _log(f"restored {sub} progress from {repo()} into {state_dir}")
        return True
    except Exception as e:  # noqa: BLE001
        _log(f"pull failed (training continues from local state): {e}")
        return False


def push(state_dir, sub: str) -> bool:
    state_dir = Path(state_dir)
    if not repo() or not state_dir.exists():
        return False
    try:
        ensure_repo()
        _api().upload_folder(repo_id=repo(), folder_path=str(state_dir), path_in_repo=sub,
                             ignore_patterns=_SKIP, commit_message=f"{sub} checkpoint")
        _log(f"saved {sub} to {repo()}")
        return True
    except Exception as e:  # noqa: BLE001
        _log(f"push failed (will retry at the next checkpoint): {e}")
        return False
