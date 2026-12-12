"""Stress and resilience test of the real Flexie core, in the sandbox (evals/sandbox.py), with a fake AI model.

  python -m evals.stress_run                    # standard: 300-command soak, 2,000-fact memory scale (~2-4 min)
  python -m evals.stress_run --level stress     # 1,000-command soak, 10,000-fact memory scale (~6-12 min)

Phases (each reports numbers and pass / warn / fail):
  soak        many mixed local commands in a row: latency over time, RAM and thread growth (leaks), errors
  burst       40 commands queued at once on the real action worker, then "stop" while 30 more wait
  memory      thousands of remembered facts: remember / search / forget latency as the store grows
  resilience  AI model crashing, every AI provider down, internet down, a damaged database file, a huge input

The fake model answers instantly, so the numbers measure Flexie itself, cost nothing and repeat run to run.
Every phase stops early when the machine has less than LOW_MEMORY_MB free, and says so.
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
LOW_MEMORY_MB = 700

LEVELS = {"standard": {"soak": 300, "facts": 2000}, "stress": {"soak": 1000, "facts": 10000},
          "quick": {"soak": 100, "facts": 500}}

# Local, read-mostly commands a person really says; none needs the internet.
SOAK_COMMANDS = ["what is 25 times 4", "convert 10 km to miles", "generate a uuid", "what time is it",
                 "what can you do", "system status", "list my reminders", "give me a strong password",
                 "split 1200 between 4 people with 10 percent tip", "sha256 hash of hello", "which model are you using",
                 "hello there", "what profile am I using", "list my routines", "how old am i if i was born in 2000",
                 "remember that test fact {i} is value {i}", "take a note stress note {i}", "generate lorem ipsum"]


def _pct(values, q):
    if not values:
        return None
    s = sorted(values)
    return round(s[min(len(s) - 1, int(q * (len(s) - 1)))], 2)


class Sampler:
    """RAM, threads and CPU of this process every half second."""

    def __init__(self):
        import psutil
        self.p = psutil.Process()
        self.psutil = psutil
        self.series: list[dict] = []
        self.t0 = time.perf_counter()
        self._stop = threading.Event()
        self.p.cpu_percent(None)
        threading.Thread(target=self._run, daemon=True, name="stress-sampler").start()

    def _run(self):
        while not self._stop.wait(0.5):
            self.series.append({"t": round(time.perf_counter() - self.t0, 1),
                                "rss_mb": round(self.p.memory_info().rss / 2**20, 1),
                                "threads": threading.active_count(), "cpu": self.p.cpu_percent(None)})

    def free_mb(self) -> float:
        return self.psutil.virtual_memory().available / 2**20

    def rss(self) -> float:
        return self.p.memory_info().rss / 2**20

    def stop(self):
        self._stop.set()


def _build(live: bool):
    from evals import sandbox
    sandbox.install_guards(live=live)
    import logging
    logging.disable(logging.WARNING)
    from core.controller import FlexieController
    from core.orchestrator import FlexieOrchestrator
    orch = FlexieOrchestrator()
    said: list[str] = []
    orch.speak = lambda text, silent=False, record_chat=True: said.append(str(text))
    sandbox.guard_flexie(orch)
    if getattr(orch, "voice", None) is not None:
        orch.voice.confirm = lambda q: False
    ctl = FlexieController(orch, orch.handle_command)
    orch.controller = ctl
    orch.handle_command = lambda cmd, *a, **k: ctl.execute(cmd, *a, **k)
    return orch, ctl, said


def _fake_model(orch, mode: str = "ok"):
    """Replace the model calls: 'ok' answers instantly, 'raise' crashes, 'real' puts the real brain back."""
    brain = getattr(orch, "brain", None)
    if brain is None:
        return
    if not hasattr(brain, "_real_ask"):
        brain._real_ask = brain.ask
        brain._real_stream = getattr(brain, "ask_stream", None)
    if mode == "real":
        brain.ask = brain._real_ask
        if brain._real_stream:
            brain.ask_stream = brain._real_stream
        return

    def ask(*a, **k):
        if mode == "raise":
            raise RuntimeError("simulated model crash")
        return "This is a short test answer."
    brain.ask = ask
    brain.ask_stream = lambda *a, **k: iter([ask(*a, **k)])


def _timed(ctl, said, cmd, timeout=20.0):
    said.clear()
    box = {}

    def work():
        try:
            box["status"] = ctl.execute(cmd)
        except BaseException as e:  # noqa: BLE001
            box["error"] = f"{type(e).__name__}: {e}"[:200]
    t0 = time.perf_counter()
    th = threading.Thread(target=work, daemon=True)
    th.start()
    th.join(timeout)
    return {"ms": round((time.perf_counter() - t0) * 1000, 1), "hung": th.is_alive(), "error": box.get("error", ""),
            "reply": " | ".join(said)[:200]}


# ------------------------------------------------------------------------------------------------ phases
def phase_soak(orch, ctl, said, sampler, n: int) -> dict:
    _fake_model(orch, "ok")
    lat, errors, hung, stopped = [], [], 0, ""
    rss0, thr0 = sampler.rss(), threading.active_count()
    marks = []
    for i in range(n):
        if sampler.free_mb() < LOW_MEMORY_MB:
            stopped = f"stopped early after {i} commands: less than {LOW_MEMORY_MB} MB free"
            break
        cmd = SOAK_COMMANDS[i % len(SOAK_COMMANDS)].format(i=i)
        r = _timed(ctl, said, cmd)
        lat.append(r["ms"])
        if r["hung"]:
            hung += 1
        if r["error"]:
            errors.append(f"{cmd}: {r['error']}")
        if i % max(1, n // 20) == 0:
            marks.append({"i": i, "rss_mb": round(sampler.rss(), 1), "threads": threading.active_count()})
    done = len(lat)
    tenth = max(1, done // 10)
    first, last = lat[:tenth], lat[-tenth:]
    rss1, thr1 = sampler.rss(), threading.active_count()
    # growth after warm-up (caches, lazy imports and the first database pages fill during the first 20%)
    warm = next((m for m in marks if m["i"] >= done * 0.2), marks[0] if marks else {"i": 0, "rss_mb": rss0})
    growth = (rss1 - warm["rss_mb"]) / max(1, done - warm["i"]) * 100
    slow = (statistics.median(last) / max(0.1, statistics.median(first))) if first and last else 1.0
    status = "fail" if errors or hung else "warn" if (growth > 5 or slow > 2.0 or thr1 - thr0 > 20 or stopped) else "pass"
    return {"name": "soak", "status": status, "commands": done, "errors": len(errors), "error_samples": errors[:5],
            "hung": hung, "p50_ms": _pct(lat, .5), "p95_ms": _pct(lat, .95), "p99_ms": _pct(lat, .99),
            "first_10pct_p50_ms": _pct(first, .5), "last_10pct_p50_ms": _pct(last, .5), "slowdown_x": round(slow, 2),
            "rss_start_mb": round(rss0, 1), "rss_after_warmup_mb": warm["rss_mb"], "rss_end_mb": round(rss1, 1),
            "rss_growth_mb_per_100": round(growth, 2),
            "threads_start": thr0, "threads_end": thr1, "marks": marks, "latencies": lat, "stopped": stopped}


def phase_burst(orch, ctl, said) -> dict:
    _fake_model(orch, "ok")
    orch.stop_event.clear()
    threading.Thread(target=orch._action_worker, daemon=True, name="stress-action-worker").start()
    time.sleep(0.3)
    cmds = [SOAK_COMMANDS[i % 15] for i in range(40)]
    items = [(c, threading.Event(), []) for c in cmds]
    t0 = time.perf_counter()
    for it in items:
        orch.cmd_queue.put(it)
    finished = all(it[1].wait(max(0.1, 120 - (time.perf_counter() - t0))) for it in items)
    drain_s = round(time.perf_counter() - t0, 2)
    failures = sum(1 for it in items if it[2] and not getattr(it[2][0], "success", True))

    # "stop" while 30 commands wait: everything waiting must be released fast and nothing must run afterwards
    orch.stop_event.clear()
    waiting = [("what is 25 times 4", threading.Event(), []) for _ in range(30)]
    for it in waiting:
        orch.cmd_queue.put(it)
    time.sleep(0.05)
    t1 = time.perf_counter()
    orch.interrupt("stress test stop", explicit=True)
    released = all(it[1].wait(5) for it in waiting)
    stop_s = round(time.perf_counter() - t1, 3)
    left = orch.cmd_queue.qsize() if hasattr(orch.cmd_queue, "qsize") else 0
    orch.stop_event.clear()
    status = "fail" if not finished or not released else "warn" if drain_s > 30 or stop_s > 1.5 else "pass"
    return {"name": "burst", "status": status, "queued": len(items), "all_finished": finished, "drain_s": drain_s,
            "per_command_ms": round(drain_s * 1000 / len(items), 1), "failed_results": failures,
            "stop_released_all": released, "stop_seconds": stop_s, "left_in_queue": left}


def phase_memory(sampler, facts: int) -> dict:
    import tempfile

    from core.memory_manager import MemoryManager
    tmp = tempfile.mkdtemp(dir=os.environ.get("FLEXIE_DATA_DIR") or None)
    MemoryManager.DB_PATH = os.path.join(tmp, "scale.db")
    mm = MemoryManager()
    mm._WIKI_DEBOUNCE_SECONDS = 10**9
    mm.export_to_markdown = lambda *a, **k: ""
    blocks, stopped = [], ""
    t_block, block_lat = time.perf_counter(), []
    for i in range(facts):
        if i % 500 == 0 and sampler.free_mb() < LOW_MEMORY_MB:
            stopped = f"stopped early at {i} facts: less than {LOW_MEMORY_MB} MB free"
            break
        t = time.perf_counter()
        mm.remember(f"stress_fact_{i}", f"the value of item {i} is {i * 7} in project {i % 37}")
        block_lat.append((time.perf_counter() - t) * 1000)
        if (i + 1) % max(1, facts // 5) == 0:
            blocks.append({"facts": i + 1, "remember_p50_ms": _pct(block_lat, .5),
                           "block_s": round(time.perf_counter() - t_block, 2)})
            block_lat, t_block = [], time.perf_counter()
    search = []
    for q in range(50):
        t = time.perf_counter()
        mm.search(f"value of item {q * 13} project {q % 37}", limit=5)
        search.append((time.perf_counter() - t) * 1000)
    forget = []
    for i in range(0, min(100, facts)):
        t = time.perf_counter()
        mm.forget(f"stress_fact_{i}")
        forget.append((time.perf_counter() - t) * 1000)
    size_mb = round(os.path.getsize(MemoryManager.DB_PATH) / 2**20, 2) if os.path.exists(MemoryManager.DB_PATH) else None
    first, last = (blocks[0]["remember_p50_ms"], blocks[-1]["remember_p50_ms"]) if blocks else (None, None)
    growth = round(last / max(0.01, first), 2) if first and last else None
    s_p50 = _pct(search, .5)
    status = "warn" if (stopped or (growth and growth > 3) or (s_p50 and s_p50 > 100)) else "pass"
    return {"name": "memory", "status": status, "facts": blocks[-1]["facts"] if blocks else 0, "blocks": blocks,
            "remember_slowdown_x": growth, "search_p50_ms": s_p50, "search_p95_ms": _pct(search, .95),
            "forget_p50_ms": _pct(forget, .5), "db_mb": size_mb, "stopped": stopped}


def phase_resilience(orch, ctl, said) -> dict:
    cases = []

    def case(name, cmd, setup=None, limit_s=15.0):
        if setup:
            setup()
        r = _timed(ctl, said, cmd, timeout=limit_s + 10)
        ok = not r["hung"] and not r["error"] and bool(r["reply"].strip()) and r["ms"] <= limit_s * 1000
        cases.append({"case": name, "command": cmd[:60], "ok": ok, "ms": r["ms"], "error": r["error"],
                      "reply": r["reply"][:140], "limit_s": limit_s})

    case("AI model crashes", "explain how rainbows form in two sentences", lambda: _fake_model(orch, "raise"))
    case("every AI provider down (no keys, no local model)", "explain how rainbows form in two sentences",
         lambda: _fake_model(orch, "real"))
    case("internet down", "what's the weather in delhi", lambda: _fake_model(orch, "ok"))
    case("huge input (6,000 characters)", "remember " + "lorem ipsum " * 500)

    # a damaged database file must not crash start-up of the memory store
    import tempfile

    from core.memory_manager import MemoryManager
    bad = os.path.join(tempfile.mkdtemp(dir=os.environ.get("FLEXIE_DATA_DIR") or None), "damaged.db")
    with open(bad, "wb") as fh:
        fh.write(b"this is not a sqlite database" * 200)
    old = MemoryManager.DB_PATH
    MemoryManager.DB_PATH = bad
    t = time.perf_counter()
    try:
        mm = MemoryManager()
        ok_store = mm.remember("after_damage", "still works") is not None
        err = ""
    except Exception as e:  # noqa: BLE001
        ok_store, err = False, f"{type(e).__name__}: {e}"[:200]
    MemoryManager.DB_PATH = old
    cases.append({"case": "damaged memory database file", "command": "(start the memory store)", "ok": not err,
                  "ms": round((time.perf_counter() - t) * 1000, 1), "error": err,
                  "reply": "store usable" if ok_store else "store opened, writes not kept", "limit_s": 5})
    _fake_model(orch, "ok")
    status = "pass" if all(c["ok"] for c in cases) else "fail"
    return {"name": "resilience", "status": status, "passed": sum(c["ok"] for c in cases), "total": len(cases),
            "cases": cases}


def inside(level: str) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    cfg = LEVELS[level]
    sampler = Sampler()
    orch, ctl, said = _build(live=False)
    time.sleep(3)
    out = {"level": level, "idle_rss_mb": round(sampler.rss(), 1), "free_mb_at_start": round(sampler.free_mb())}
    phases = []
    # burst runs last: it starts the real action worker, after which commands from other threads are queued
    # (answered later) instead of run directly, which the timed phases cannot see
    for name, fn in (("soak", lambda: phase_soak(orch, ctl, said, sampler, cfg["soak"])),
                     ("resilience", lambda: phase_resilience(orch, ctl, said)),
                     ("memory", lambda: phase_memory(sampler, cfg["facts"])),
                     ("burst", lambda: phase_burst(orch, ctl, said))):
        t = time.perf_counter()
        try:
            res = fn()
        except Exception as e:  # noqa: BLE001
            res = {"name": name, "status": "fail", "error": f"{type(e).__name__}: {e}"[:300]}
        res["seconds"] = round(time.perf_counter() - t, 1)
        phases.append(res)
        print(f"PHASE {name}: {res['status']} ({res['seconds']} s)", flush=True)
    sampler.stop()
    series = sampler.series
    step = max(1, len(series) // 300)
    out.update(phases=phases, series=series[::step], peak_rss_mb=max((s["rss_mb"] for s in series), default=None),
               peak_threads=max((s["threads"] for s in series), default=None),
               avg_cpu=round(statistics.mean(s["cpu"] for s in series), 1) if series else None)
    print("STRESS_JSON " + json.dumps(out), flush=True)
    sys.stdout.flush()
    os._exit(0)


def run(level: str = "standard", keep: bool = False) -> dict:
    """Create a sandbox, run the stress test inside it, delete it, return the result. Never raises."""
    from evals import sandbox
    root = sandbox.create(live=False)
    t0 = time.perf_counter()
    try:
        try:
            p = sandbox.run_inside(root, "evals.stress_run", ["--level", level], False, timeout=3600)
            out = p.stdout + p.stderr
        except Exception as e:  # noqa: BLE001
            out = f"[sandbox run failed: {type(e).__name__}: {e}]"
    finally:
        if not keep:
            sandbox.remove(root)
    line = next((ln for ln in out.splitlines() if ln.startswith("STRESS_JSON ")), None)
    if not line:
        return {"level": level, "complete": False, "phases": [], "tail": out[-3000:],
                "seconds": round(time.perf_counter() - t0)}
    res = json.loads(line[12:])
    res.update(complete=True, seconds=round(time.perf_counter() - t0))
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--level", choices=list(LEVELS), default="standard")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.inside:
        return inside(a.level)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    r = run(a.level, a.keep)
    if not r.get("complete"):
        print("The stress run did not finish:\n" + r.get("tail", ""))
        return 1
    for ph in r["phases"]:
        keys = {k: v for k, v in ph.items() if not isinstance(v, (list, dict)) and k not in ("name", "status")}
        print(f"{ph['status'].upper():4}  {ph['name']:10} {keys}")
        for c in ph.get("cases", []):
            print(f"        {'ok ' if c['ok'] else 'BAD'} {c['case']}: {c['ms']} ms {c['error'] or c['reply'][:80]}")
    print(f"peak RSS {r['peak_rss_mb']} MB, peak threads {r['peak_threads']}, average CPU {r['avg_cpu']}% ({r['seconds']} s)")
    RESULTS.mkdir(parents=True, exist_ok=True)
    out = RESULTS / f"stress-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps(r, indent=2), encoding="utf-8")
    print("Saved", out)
    return 1 if any(ph["status"] == "fail" for ph in r["phases"]) else 0


if __name__ == "__main__":
    sys.exit(main())
