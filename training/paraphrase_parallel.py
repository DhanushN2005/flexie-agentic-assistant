"""Finish paraphrase2 with a few parallel workers (the sequential version needs ~45 min).

  python -m training.paraphrase_parallel [workers]      resumes: commands already in paraphrased2.jsonl are skipped
"""
from __future__ import annotations

import json
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from training.make_dataset import DATA, STYLE, _groq, _lines


def main(workers: int = 2) -> None:
    rows = [json.loads(x) for x in (DATA / "canonical2.jsonl").read_text(encoding="utf-8").splitlines()]
    out_path = DATA / "paraphrased2.jsonl"
    done = {json.loads(x)["command"] for x in out_path.read_text(encoding="utf-8").splitlines()} if out_path.exists() else set()
    todo = [r for r in rows if r["command"] not in done]
    print(len(todo), "to paraphrase with", workers, "workers", flush=True)
    lock = threading.Lock()
    count = [0]

    def work(r):
        text = None
        for attempt in range(12):                     # a rate limit (HTTP 429) is waited out, never fatal
            try:
                text = _groq(f'The command is: "{r["command"]}"' + chr(10) + STYLE.format(n=8))
                break
            except (SystemExit, Exception) as e:      # noqa: BLE001 - _groq raises SystemExit after its own retries
                print("retry", attempt, str(e)[:50], flush=True)
                time.sleep(30 * (attempt + 1))
        if text is None:
            return
        time.sleep(2)                                 # stay under the per-minute quota
        ph = [p for p in _lines(text) if 3 <= len(p) <= 160][:8]
        with lock:
            with out_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({**r, "paraphrases": ph}) + chr(10))
            count[0] += 1
            if count[0] % 25 == 0:
                print(count[0], "done", flush=True)

    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(work, todo))
    print("finished", flush=True)


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 2)
