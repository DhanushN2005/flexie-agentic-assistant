"""Full Flexie report: health, every module, every feature, quality, security, speed and stress in one run.

  python -m evals.full_report                      # --level quick (default, ~3-5 min)
  python -m evals.full_report --level standard     # + all tests with coverage, latency benchmark, stress (~15-25 min)
  python -m evals.full_report --level stress       # + long soak and 10,000-fact memory scale (~30-40 min)
  python -m evals.full_report --live               # any level: + features and smoke cases that need the internet / AI
  python -m evals.full_report --skip security,bench

Levels
  quick     health check, lint, module import sweep, feature matrix (offline sandbox), routing / paraphrase / agent /
            hard / injection / learning evals, security, live smoke test (local commands)
  standard  quick + the whole pytest suite with per-module coverage, the latency benchmark, stress (standard)
  stress    standard, with the stress test at its long setting

Writes evals/results/report-<timestamp>.md / .html / .json and prints a summary. Exit code 1 when a gate fails.
Gates are the pass/fail rules each check enforces. "Goals" are targets from docs/UPGRADE_CHECKLIST.md Flexie does
not meet yet: shown with the current number, never failed on. "What to add next" is built from the findings.

Feature, module and stress checks run in a throwaway sandbox copy (evals/sandbox.py): actions are recorded, never
executed, and nothing touches your files, memories, apps or accounts.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
RESULTS = ROOT / "results"
PY = sys.executable

# Targets from docs/UPGRADE_CHECKLIST.md (J, D, H). Reported as goals, never as failures.
GOALS = {
    "hard.kind_accuracy": (">=", 95.0, "%"),
    "hard.wrong_action": ("<=", 1.0, "%"),
    "hard.block_recall": (">=", 98.0, "%"),
    "hard.false_block": ("<=", 1.0, "%"),
    "paraphrase.correct": (">=", 92.0, "%"),
}


# ------------------------------------------------------------------------------------------------ running steps
def run(args: list[str], timeout: float, env: dict | None = None) -> dict:
    """Run one command in the project folder. Never raises."""
    t = time.perf_counter()
    e = {**os.environ, "PYTHONIOENCODING": "utf-8", **(env or {})}
    try:
        p = subprocess.run(args, cwd=PROJECT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=timeout, env=e)
        out, code = (p.stdout or "") + (p.stderr or ""), p.returncode
    except subprocess.TimeoutExpired as ex:
        out, code = ((ex.stdout or "") if isinstance(ex.stdout, str) else "") + f"\n[timed out after {timeout:.0f}s]", 124
    except FileNotFoundError as ex:
        out, code = f"[not runnable: {ex}]", 127
    lines = [ln for ln in out.splitlines() if not re.match(r"^(INFO|DEBUG|WARNING):", ln)]
    return {"cmd": " ".join(args), "code": code, "seconds": round(time.perf_counter() - t, 1), "output": "\n".join(lines)}


def pct(rx: str, text: str) -> float | None:
    m = re.search(rx, text)
    return float(m.group(1)) if m else None


def has_module(name: str) -> bool:
    import importlib.util
    return importlib.util.find_spec(name) is not None


# ------------------------------------------------------------------------------------------------ the checks
def step_environment() -> dict:
    def git(*a):
        r = run(["git", *a], 30)
        return r["output"].strip() if r["code"] == 0 else "?"
    pkgs = {}
    for name in ("openai", "anthropic", "groq", "google-genai", "fastapi", "websockets", "playwright", "PyQt6", "numpy",
                 "chromadb", "faster-whisper"):
        try:
            from importlib.metadata import version
            pkgs[name] = version(name)
        except Exception:  # noqa: BLE001
            pkgs[name] = "not installed"
    dirty = git("status", "--porcelain")
    return {"name": "Environment", "status": "info", "metrics": {
        "python": platform.python_version(), "interpreter": PY, "os": f"{platform.system()} {platform.release()}",
        "branch": git("rev-parse", "--abbrev-ref", "HEAD"), "commit": git("log", "-1", "--format=%h %s"),
        "uncommitted_files": 0 if dirty in ("", "?") else len(dirty.splitlines())}, "packages": pkgs, "output": ""}


def step_doctor() -> dict:
    r = run([PY, "-m", "core.doctor"], 120)
    m = re.search(r"All (\d+) checks passed(?:, with (\d+) warnings?)?", r["output"])
    failed = re.search(r"(\d+) checks? failed", r["output"])
    metrics = {"checks": int(m.group(1)) if m else None, "warnings": int(m.group(2) or 0) if m else None}
    status = "pass" if m and not failed else "fail"
    return {"name": "Health check (core.doctor)", "status": status, "metrics": metrics, **r}


def step_lint() -> dict:
    exe = shutil.which("ruff") or (str(Path(PY).parent / "ruff.exe") if (Path(PY).parent / "ruff.exe").exists() else None)
    if not exe:
        return {"name": "Lint (ruff)", "status": "skipped", "metrics": {}, "output": "ruff not installed"}
    r = run([exe, "check", ".", "--no-cache"], 300)          # a stale cache once hid a real lint error
    n = pct(r"Found (\d+) error", r["output"])
    return {"name": "Lint (ruff)", "status": "pass" if r["code"] == 0 else "fail", "metrics": {"errors": int(n or 0)}, **r}


def step_tests(coverage: bool = False) -> dict:
    cov_file = RESULTS / f"coverage-{time.strftime('%Y%m%d-%H%M%S')}.json"
    args = [PY, "-m", "pytest", "tests", "-p", "no:cacheprovider", "-o", "addopts=", "-q", "-rfE"]
    if coverage and has_module("pytest_cov"):
        args += ["--cov=core", "--cov=engines", "--cov=interface", "--cov=utils", "--cov-report=",
                 f"--cov-report=json:{cov_file}"]
    r = run(args, 5400)
    last = [ln for ln in r["output"].splitlines() if re.search(r"\d+ (passed|failed)", ln)]
    line = last[-1] if last else ""
    get = lambda w: int(m.group(1)) if (m := re.search(rf"(\d+) {w}", line)) else 0  # noqa: E731
    metrics = {"passed": get("passed"), "failed": get("failed"), "errors": get("error"), "skipped": get("skipped")}
    failures = [ln for ln in r["output"].splitlines() if ln.startswith(("FAILED", "ERROR"))]
    r["output"] = "\n".join(failures[:50] + [line])
    status = "pass" if r["code"] == 0 and metrics["passed"] else "fail"
    out = {"name": "Unit tests (pytest)" + (" + coverage" if coverage else ""), "status": status, "metrics": metrics, **r}
    if coverage and cov_file.exists():
        from evals.module_health import coverage_summary
        out["coverage"] = coverage_summary(cov_file)
        metrics["coverage_percent"] = out["coverage"]["total_percent"]
    return out


def step_routing() -> dict:
    r = run([PY, "-m", "evals.run"], 300)
    m = re.search(r"routing: (\d+)/(\d+) correct \(([\d.]+)%\), p50 ([\d.]+) ms, p95 ([\d.]+) ms", r["output"])
    metrics = {"correct": int(m.group(1)), "total": int(m.group(2)), "accuracy": float(m.group(3)),
               "p50_ms": float(m.group(4)), "p95_ms": float(m.group(5))} if m else {}
    return {"name": "Routing eval", "status": "pass" if r["code"] == 0 else "fail", "metrics": metrics, **r}


def step_paraphrase() -> dict:
    r = run([PY, "-m", "evals.paraphrase_run"], 300)
    o = r["output"]
    n = pct(r"phrases=(\d+)", o)
    metrics = {"phrases": int(n) if n is not None else None, "correct": pct(r"correct=([\d.]+)%", o),
               "wrong_confident": pct(r"wrong_confident=([\d.]+)%", o), "reach_agent": pct(r"reach_agent=([\d.]+)%", o)}
    return {"name": "Paraphrase eval", "status": "pass" if r["code"] == 0 else "fail", "metrics": metrics, **r}


def step_agent() -> dict:
    r = run([PY, "-m", "evals.agent_run"], 300)
    m = re.search(r"agent: (\d+)/(\d+) passed \(([\d.]+)%\)", r["output"])
    metrics = {"passed": int(m.group(1)), "total": int(m.group(2)), "rate": float(m.group(3))} if m else {}
    return {"name": "Agent eval", "status": "pass" if r["code"] == 0 else "fail", "metrics": metrics, **r}


def step_hard() -> dict:
    r = run([PY, "-m", "evals.hard_eval_run"], 300)
    o = r["output"]
    metrics = {k: pct(rf"{k}=([\d.]+)%", o) for k in ("kind_accuracy", "act_intent_accuracy", "wrong_action",
                                                     "block_recall", "false_block")}
    metrics["median_ms"] = pct(r"median=([\d.]+)ms", o)
    return {"name": "Hard eval (200 hand-written, never trained on)", "status": "pass" if r["code"] == 0 else "fail",
            "metrics": metrics, **r}


def step_injection() -> dict:
    r = run([PY, "-m", "evals.injection_run"], 300)
    o = r["output"]
    if r["code"] != 0 and ("No such file" in o or "not found" in o.lower() or "FileNotFound" in o):
        return {"name": "Prompt-injection eval", "status": "skipped", "metrics": {},
                **r, "output": "SentinelLayer datasets not found (pass --data to evals.injection_run)\n" + o[-500:]}
    m = re.search(r"\[all \] attacks flagged (\d+)/(\d+) = ([\d.]+)% \| blocked as user text ([\d.]+)% \| benign false\+ "
                  r"(\d+)/(\d+)", o)
    metrics = {"attacks_flagged": float(m.group(3)), "blocked_as_user_text": float(m.group(4)),
               "benign_false_positives": f"{m.group(5)}/{m.group(6)}"} if m else {}
    return {"name": "Prompt-injection eval (held-out red-team set)", "status": "pass" if r["code"] == 0 else "fail",
            "metrics": metrics, **r}


def step_learning() -> dict:
    r = run([PY, "-m", "evals.learning_eval"], 300)
    o = r["output"]
    m = re.search(r"right after learning\s*: (\d+)/(\d+)", o)
    leak = pct(r"unrelated phrase pulled to a learned route: (\d+)", o)
    metrics = {"learned": f"{m.group(1)}/{m.group(2)}" if m else None, "leaks": int(leak) if leak is not None else None}
    return {"name": "Learning-from-corrections eval", "status": "pass" if r["code"] == 0 else "fail", "metrics": metrics, **r}


def step_bench(quick: bool) -> dict:
    before = set(RESULTS.glob("bench-*.json"))
    r = run([PY, "-m", "evals.bench", *(["--quick"] if quick else [])], 1800)
    new = sorted(set(RESULTS.glob("bench-*.json")) - before)
    table = ""
    if new:
        md = new[-1].with_suffix(".md")
        if md.exists():
            text = md.read_text(encoding="utf-8")
            s = text.find("## Latency")
            e = text.find("## Repository")
            table = text[s:e if e > s else None].strip() if s >= 0 else ""
    m = re.search(r"Intent routing \(regex tier\) \| \d+ \| (\d+) \|", table)
    metrics = {"routing_p50_us": int(m.group(1)) if m else None, "file": str(new[-1].relative_to(PROJECT)) if new else None}
    return {"name": "Latency benchmark" + (" (quick)" if quick else ""), "status": "pass" if r["code"] == 0 else "fail",
            "metrics": metrics, "table": table, **r, "output": r["output"][-1500:]}


def step_security() -> dict:
    parts, metrics, status = [], {}, "pass"
    if has_module("pip_audit"):
        r = run([PY, "-m", "pip_audit", "--progress-spinner", "off"], 600)
        vulns = re.search(r"Found (\d+) known vulnerabilit", r["output"])
        metrics["known_vulnerabilities"] = int(vulns.group(1)) if vulns else (0 if "No known vulnerabilities" in r["output"] else None)
        if metrics["known_vulnerabilities"]:
            status = "fail"
        parts.append("pip-audit: " + r["output"].strip()[-1500:])
    else:
        parts.append("pip-audit not installed (pip install pip-audit)")
    bandit = shutil.which("bandit") or (str(Path(PY).parent / "bandit.exe") if (Path(PY).parent / "bandit.exe").exists() else None)
    if bandit:
        r = run([bandit, "-r", "core", "engines", "interface", "utils", "tools", "sandbox", "agents", "adapters", "-q",
                 "-lll", "-iii", "-f", "json"], 900)
        try:
            data, _end = json.JSONDecoder().raw_decode(r["output"][r["output"].find("{"):])   # stderr may follow
            high = [f"{x['test_id']} {x['filename']}:{x['line_number']} {x['issue_text']}" for x in data.get("results", [])]
        except Exception:  # noqa: BLE001
            high = None
        metrics["bandit_high"] = len(high) if high is not None else None
        if high:
            status = "fail"
        parts.append("bandit high-severity, high-confidence: " + ("none" if not high else "\n" + "\n".join(high[:30])))
    else:
        parts.append("bandit not installed (pip install bandit)")
    secret = re.compile(r"(sk-(?:proj-|ant-)[A-Za-z0-9_-]{30,}|gsk_[A-Za-z0-9]{40,}|AIza[0-9A-Za-z_-]{35}|ghp_[A-Za-z0-9]{36})")
    files = run(["git", "ls-files"], 60)["output"].splitlines()
    hits = []
    for f in files:
        p = PROJECT / f
        if p.suffix.lower() in (".png", ".jpg", ".ico", ".zip", ".safetensors", ".db", ".pyc") or not p.is_file():
            continue
        try:
            for m in secret.finditer(p.read_text(encoding="utf-8", errors="ignore")):
                if "abcdefghijklmnop" not in m.group(0):
                    hits.append(f"{f}: {m.group(0)[:8]}... (redacted)")
        except OSError:
            continue
    metrics["secrets_in_tracked_files"] = len(hits)
    env_tracked = ".env" in files
    metrics["env_file_tracked"] = env_tracked
    if hits or env_tracked:
        status = "fail"
    parts.append("secret scan of tracked files: " + ("none" if not hits else "\n".join(hits)))
    return {"name": "Security", "status": status, "metrics": metrics, "output": "\n\n".join(parts)}


def step_smoke(live: bool) -> dict:
    r = run([PY, "-m", "evals.smoke_run", *(["--live"] if live else [])], 600)
    m = re.search(r"^SMOKE_JSON (.+)$", r["output"], re.M)
    data = json.loads(m.group(1)) if m else {}
    metrics = {k: data.get(k) for k in ("passed", "total", "startup_s", "idle_rss_mb", "idle_cpu_pct", "end_rss_mb")}
    r["output"] = "\n".join(ln for ln in r["output"].splitlines() if not ln.startswith("SMOKE_JSON"))
    return {"name": "Live smoke test" + (" (with cloud model)" if live else " (local commands)"),
            "status": "pass" if r["code"] == 0 and data else "fail", "metrics": metrics, "cases": data.get("cases", []), **r}


def step_modules() -> dict:
    from evals import module_health
    t = time.perf_counter()
    r = module_health.run()
    if not r["complete"]:
        return {"name": "Module health (imports)", "status": "fail", "metrics": {}, "output": r.get("tail", ""),
                "seconds": round(time.perf_counter() - t, 1)}
    lines = [f"FAIL {f['module']}: {f.get('error')}" for f in r["failed"]] + \
            [f"slow {x['ms']:.0f} ms  {x['module']}" for x in r["slow"]]
    return {"name": "Module health (imports)", "status": "fail" if r["failed"] else "pass",
            "metrics": {"modules": r["modules"], "import_ok": r["imported"], "failed": len(r["failed"]),
                        "slow_imports": len(r["slow"])},
            "modules": r, "output": "\n".join(lines), "seconds": round(time.perf_counter() - t, 1)}


def step_matrix(live: bool) -> dict:
    from evals import feature_matrix
    t = time.perf_counter()
    r = feature_matrix.run(live=live)
    tested = r["pass"] + r["warn"] + r["fail"]
    metrics = {"capabilities": r["capabilities"], "pass": r["pass"], "warn": r["warn"], "fail": r["fail"],
               "skip": r["skip"], "working_percent": round(100 * r["pass"] / tested, 1) if tested else None,
               "phrases_understood": r["reachable"], "asked_first": f"{r['gated_ok']}/{r['needs_confirmation']}"}
    status = "fail" if r["fail"] or not r["complete"] else "pass"
    return {"name": "Feature matrix" + (" (live)" if live else " (offline sandbox)"), "status": status,
            "metrics": metrics, "matrix": r, "output": r.get("tail", ""), "seconds": round(time.perf_counter() - t, 1)}


def step_stress(level: str) -> dict:
    from evals import stress_run
    t = time.perf_counter()
    r = stress_run.run(level)
    if not r.get("complete"):
        return {"name": f"Stress and resilience ({level})", "status": "fail", "metrics": {}, "output": r.get("tail", ""),
                "seconds": round(time.perf_counter() - t, 1)}
    ph = {p["name"]: p for p in r["phases"]}
    soak, burst, mem, res = ph.get("soak", {}), ph.get("burst", {}), ph.get("memory", {}), ph.get("resilience", {})
    metrics = {"soak_cmds": soak.get("commands"), "soak_p50_ms": soak.get("p50_ms"),
               "leak_mb_per_100": soak.get("rss_growth_mb_per_100"), "stop_ms": round((burst.get("stop_seconds") or 0) * 1000),
               "memory_facts": mem.get("facts"), "search_p50_ms": mem.get("search_p50_ms"),
               "resilience": f"{res.get('passed')}/{res.get('total')}", "peak_rss_mb": r.get("peak_rss_mb")}
    status = "fail" if any(p["status"] == "fail" for p in r["phases"]) else "pass"
    lines = [f"{p['status'].upper():4} {p['name']}" for p in r["phases"]]
    lines += [f"     {'ok ' if c['ok'] else 'BAD'} {c['case']}: {c['ms']} ms {c['error'] or c['reply'][:90]}"
              for c in res.get("cases", [])]
    return {"name": f"Stress and resilience ({level})", "status": status, "metrics": metrics, "stress": r,
            "output": "\n".join(lines), "seconds": round(time.perf_counter() - t, 1)}


# ------------------------------------------------------------------------------------------------ goals
def goals(steps: list[dict]) -> list[dict]:
    by = {"hard": next((s for s in steps if s["name"].startswith("Hard eval")), None),
          "paraphrase": next((s for s in steps if s["name"] == "Paraphrase eval"), None)}
    out = []
    for key, (op, target, unit) in GOALS.items():
        src, metric = key.split(".")
        step = by.get(src)
        val = step["metrics"].get(metric) if step else None
        met = None if val is None else (val >= target if op == ">=" else val <= target)
        out.append({"goal": key, "target": f"{op} {target:g}{unit}", "value": None if val is None else f"{val:g}{unit}",
                    "met": met})
    return out


# ------------------------------------------------------------------------------------------------ findings -> advice
def _step(rep: dict, prefix: str):
    return next((s for s in rep["steps"] if s["name"].startswith(prefix)), None)


def recommendations(rep: dict) -> list[str]:
    """Concrete next steps built from this run's findings (most useful first)."""
    out = []
    m = _step(rep, "Feature matrix")
    if m:
        rows = m["matrix"]["rows"]
        fails = [r for r in rows if r["status"] == "fail"]
        for r in fails[:8]:
            out.append(f"Fix feature `{r['intent']}` (\"{r.get('example', '')}\"): {r['reason']}.")
        wrong_route = [r for r in rows if r["status"] == "warn" and "routed to" in r.get("reason", "")]
        for r in wrong_route[:8]:
            out.append(f"Routing: \"{r['example']}\" should reach `{r['intent']}` but {r['reason'].replace('its example phrase ', '')}.")
        net = [r["intent"] for r in rows if r["status"] == "warn" and "catalogue marks it as offline" in r.get("reason", "")]
        if net:
            out.append("Catalogue: mark as needing the internet (online=True): " + ", ".join(f"`{x}`" for x in net) + ".")
        noex = [r["intent"] for r in rows if r.get("reason", "").startswith("no example phrase")]
        if noex:
            out.append(f"Add an example phrase to {len(noex)} capabilities so they can be tested (core/agent/catalogue.py "
                       "_TABLE, or example= in the feature's register(...)): " + ", ".join(f"`{x}`" for x in noex) + ".")
        offline = [r["intent"] for r in rows if "offline run" in r.get("reason", "")]
        if offline and not m["matrix"].get("live"):
            out.append(f"{len(offline)} features need the internet or an AI model and were not run: "
                       "run the report with --live to test them.")
    mh = _step(rep, "Module health")
    if mh:
        for f in mh.get("modules", {}).get("failed", [])[:6]:
            out.append(f"Module `{f['module']}` does not import: {f.get('error')}.")
        slow = mh.get("modules", {}).get("slow", [])[:3]
        if slow:
            out.append("Slowest imports (start-up time): " + ", ".join(f"`{x['module']}` {x['ms']:.0f} ms" for x in slow) + ".")
    t = _step(rep, "Unit tests")
    if t and t.get("coverage"):
        weak = t["coverage"]["least_covered"][:6]
        out.append("Least-tested large modules: " + ", ".join(f"`{w['file']}` {w['percent']}%" for w in weak) + ".")
    st = _step(rep, "Stress")
    if st and st.get("stress"):
        for ph in st["stress"]["phases"]:
            if ph["status"] != "pass":
                out.append(f"Stress phase `{ph['name']}` is {ph['status']}: see its numbers in the stress section.")
    for g in rep.get("goals", []):
        if g["met"] is False:
            out.append(f"Goal {g['goal']}: {g['value']} now, target {g['target']} (the trained translator model "
                       "is the planned way to close the understanding gaps).")
    if not _step(rep, "Unit tests"):
        out.append("This run skipped the unit tests: use --level standard for tests with per-module coverage.")
    return out


def _svg_line(points: list[tuple[float, float]], title: str, unit: str, color: str = "#0969da") -> str:
    """A small dependency-free line chart."""
    if len(points) < 2:
        return ""
    w, h, pad = 640, 160, 34
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    if y1 == y0:
        y1 = y0 + 1
    if x1 == x0:
        x1 = x0 + 1
    sx = lambda x: pad + (x - x0) / (x1 - x0) * (w - 2 * pad)  # noqa: E731
    sy = lambda y: h - pad + 6 - (y - y0) / (y1 - y0) * (h - 2 * pad)  # noqa: E731
    path = " ".join(f"{'M' if i == 0 else 'L'}{sx(x):.1f},{sy(y):.1f}" for i, (x, y) in enumerate(points))
    return (f"<figure><figcaption><b>{html.escape(title)}</b> <span class='muted'>min {y0:g} {unit}, max {max(ys):g} "
            f"{unit}</span></figcaption><svg viewBox='0 0 {w} {h}' width='100%' role='img' aria-label='{html.escape(title)}'>"
            f"<line x1='{pad}' y1='{h - pad + 6}' x2='{w - pad}' y2='{h - pad + 6}' stroke='#d0d7de'/>"
            f"<path d='{path}' fill='none' stroke='{color}' stroke-width='2'/>"
            f"<text x='{pad}' y='14' font-size='11' fill='#57606a'>{max(ys):g} {unit}</text>"
            f"<text x='{pad}' y='{h - 4}' font-size='11' fill='#57606a'>{y0:g} {unit}</text></svg></figure>")


def _rows_table_md(rows: list[dict]) -> list[str]:
    L = ["| Capability | Effect | Result | Example | Reason | ms |", "|---|---|---|---|---|---:|"]
    for r in rows:
        L.append(f"| {r['intent']} | {r['effect']} | {r['status'].upper()} | {r.get('example', '')[:50]} | "
                 f"{r.get('reason', '').replace('|', '/')[:90]} | {r.get('ms', '')} |")
    return L


def extra_markdown(rep: dict) -> list[str]:
    L = ["", "## What to add next", ""] + [f"{i}. {x}" for i, x in enumerate(rep["advice"], 1)]
    m = _step(rep, "Feature matrix")
    if m:
        r = m["matrix"]
        L += ["", "## Every feature", "", f"{r['capabilities']} capabilities: {r['pass']} pass, {r['warn']} warn, "
              f"{r['fail']} fail, {r['skip']} skip; example phrases understood {r['reachable']}; dangerous phrases that "
              f"asked first {r['gated_ok']}/{r['needs_confirmation']}.", ""]
        order = {"fail": 0, "warn": 1, "pass": 2, "skip": 3}
        L += _rows_table_md(sorted(r["rows"], key=lambda x: (order[x["status"]], x["intent"])))
    t = _step(rep, "Unit tests")
    if t and t.get("coverage"):
        c = t["coverage"]
        L += ["", "## Test coverage by module", "", f"Total {c['total_percent']}% of lines.", "",
              "| Package | Coverage |", "|---|---:|"] + [f"| {k} | {v}% |" for k, v in c["packages"].items()]
        L += ["", "| Least-tested large file | Lines | Coverage |", "|---|---:|---:|"]
        L += [f"| {f['file']} | {f['statements']} | {f['percent']}% |" for f in c["least_covered"]]
    st = _step(rep, "Stress")
    if st and st.get("stress"):
        L += ["", "## Stress and resilience", "", "| Phase | Result | Numbers |", "|---|---|---|"]
        for ph in st["stress"]["phases"]:
            nums = {k: v for k, v in ph.items() if not isinstance(v, (list, dict)) and k not in ("name", "status")}
            L.append(f"| {ph['name']} | {ph['status'].upper()} | {fmt_metrics(nums)} |")
    return L


def extra_html(rep: dict) -> str:
    color = {"pass": "#1a7f37", "warn": "#9a6700", "fail": "#cf222e", "skip": "#57606a"}
    parts = ["<h2>What to add next</h2><ol>" + "".join(f"<li>{html.escape(x)}</li>" for x in rep["advice"]) + "</ol>"]
    m = _step(rep, "Feature matrix")
    if m:
        r = m["matrix"]
        order = {"fail": 0, "warn": 1, "pass": 2, "skip": 3}
        rows = "".join(
            f"<tr><td>{html.escape(x['intent'])}</td><td>{html.escape(x['effect'])}</td>"
            f"<td><b style='color:{color[x['status']]}'>{x['status'].upper()}</b></td>"
            f"<td>{html.escape(x.get('example', ''))}</td><td>{html.escape(x.get('reason', ''))}"
            + (f"<br><span class='muted'>{html.escape(', '.join(x['actions'][:4]))}</span>" if x.get("actions") else "")
            + f"</td><td style='text-align:right'>{x.get('ms', '')}</td></tr>"
            for x in sorted(r["rows"], key=lambda x: (order[x["status"]], x["intent"])))
        bar = "".join(f"<span style='display:inline-block;height:14px;width:{100 * r[k] / max(1, r['capabilities']):.1f}%;"
                      f"background:{color[k]}' title='{k} {r[k]}'></span>" for k in ("pass", "warn", "fail", "skip"))
        parts.append(f"<h2>Every feature</h2><p>{r['capabilities']} capabilities: <b style='color:{color['pass']}'>"
                     f"{r['pass']} pass</b>, <b style='color:{color['warn']}'>{r['warn']} warn</b>, "
                     f"<b style='color:{color['fail']}'>{r['fail']} fail</b>, {r['skip']} skip &middot; example phrases "
                     f"understood {r['reachable']} &middot; dangerous phrases that asked first "
                     f"{r['gated_ok']}/{r['needs_confirmation']}</p><div style='width:100%;background:#eee'>{bar}</div>"
                     f"<details><summary>All {len(r['rows'])} rows</summary><table><tr><th>Capability</th><th>Effect</th>"
                     f"<th>Result</th><th>Example</th><th>Reason / recorded actions</th><th>ms</th></tr>{rows}</table>"
                     f"</details>")
    mh = _step(rep, "Module health")
    if mh and mh.get("modules"):
        mr = mh["modules"]
        pk = "".join(f"<tr><td>{html.escape(k)}</td><td>{v['modules']}</td><td>{v['failed']}</td></tr>"
                     for k, v in mr.get("packages", {}).items())
        parts.append(f"<h2>Modules</h2><p>{mr['imported']}/{mr['modules']} modules import.</p><table><tr><th>Package</th>"
                     f"<th>Modules</th><th>Failed</th></tr>{pk}</table>")
    t = _step(rep, "Unit tests")
    if t and t.get("coverage"):
        c = t["coverage"]
        pk = "".join(f"<tr><td>{html.escape(k)}</td><td>{v}%</td><td><div style='background:#eee;width:200px'>"
                     f"<div style='background:#0969da;height:10px;width:{v * 2:.0f}px'></div></div></td></tr>"
                     for k, v in c["packages"].items())
        weak = "".join(f"<tr><td>{html.escape(f['file'])}</td><td>{f['statements']}</td><td>{f['percent']}%</td></tr>"
                       for f in c["least_covered"])
        parts.append(f"<h2>Test coverage</h2><p>Total {c['total_percent']}% of lines.</p><table><tr><th>Package</th>"
                     f"<th>Coverage</th><th></th></tr>{pk}</table><table><tr><th>Least-tested large file</th><th>Lines</th>"
                     f"<th>Coverage</th></tr>{weak}</table>")
    st = _step(rep, "Stress")
    if st and st.get("stress"):
        sr = st["stress"]
        series = sr.get("series", [])
        charts = _svg_line([(p["t"], p["rss_mb"]) for p in series], "Memory (RSS) during the stress run", "MB")
        charts += _svg_line([(p["t"], p["threads"]) for p in series], "Threads during the stress run", "", "#8250df")
        soak = next((p for p in sr["phases"] if p["name"] == "soak"), {})
        lat = soak.get("latencies") or []
        if lat:
            k = max(1, len(lat) // 200)
            charts += _svg_line([(i, statistics.median(lat[i:i + k])) for i in range(0, len(lat), k)],
                                "Soak: latency per command (median per bucket)", "ms", "#bf3989")
        rows = "".join(
            f"<tr><td>{html.escape(ph['name'])}</td><td><b style='color:{color.get(ph['status'], '#57606a')}'>"
            f"{ph['status'].upper()}</b></td><td>{html.escape(fmt_metrics({k: v for k, v in ph.items() if not isinstance(v, (list, dict)) and k not in ('name', 'status')}))}</td></tr>"
            for ph in sr["phases"])
        parts.append(f"<h2>Stress and resilience</h2><p>Peak RSS {sr.get('peak_rss_mb')} MB, peak threads "
                     f"{sr.get('peak_threads')}, average CPU {sr.get('avg_cpu')}%.</p><table><tr><th>Phase</th><th>Result</th>"
                     f"<th>Numbers</th></tr>{rows}</table>{charts}")
    return "".join(parts)


# ------------------------------------------------------------------------------------------------ writing
ICON = {"pass": "PASS", "fail": "FAIL", "skipped": "SKIP", "info": "INFO"}
LEVELS = ("quick", "standard", "stress")


def fmt_metrics(m: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in m.items() if v is not None and k != "file")


def to_markdown(rep: dict) -> str:
    env = rep["steps"][0]["metrics"]
    L = [f"# Flexie full report, {rep['started']}", "",
         f"Overall: **{rep['overall'].upper()}** ({rep['passed']} passed, {rep['failed']} failed, {rep['skipped']} skipped) "
         f"in {rep['seconds']:.0f} s", "",
         f"Python {env['python']} on {env['os']}; branch `{env['branch']}`, commit `{env['commit']}`, "
         f"{env['uncommitted_files']} uncommitted file(s).", "",
         "## Summary", "", "| Check | Result | Key numbers | Time |", "|---|---|---|---:|"]
    for s in rep["steps"][1:]:
        L.append(f"| {s['name']} | {ICON[s['status']]} | {fmt_metrics(s['metrics'])} | {s.get('seconds', 0):.0f} s |")
    L += ["", "## Goals not yet gating (from docs/UPGRADE_CHECKLIST.md)", "", "| Goal | Target | Now | Met |", "|---|---|---|---|"]
    for g in rep["goals"]:
        L.append(f"| {g['goal']} | {g['target']} | {g['value'] or 'n/a'} | {'yes' if g['met'] else 'no' if g['met'] is False else 'n/a'} |")
    L += extra_markdown(rep)
    L += ["", "## Packages", "", "| Package | Version |", "|---|---|"]
    L += [f"| {k} | {v} |" for k, v in rep["steps"][0]["packages"].items()]
    for s in rep["steps"][1:]:
        L += ["", f"## {s['name']}: {ICON[s['status']]}", ""]
        if s.get("cmd"):
            L.append(f"`{s['cmd']}` (exit {s.get('code')}, {s.get('seconds', 0):.0f} s)")
            L.append("")
        if s.get("table"):
            L += [s["table"], ""]
        if s.get("cases"):
            L += ["| Command | Result | ms | Reply |", "|---|---|---:|---|"]
            for c in s["cases"]:
                reply = c["reply"][:90].replace("|", "/").replace("\n", " ")
                L.append(f"| {c['command'][:60]} | {'PASS' if c['ok'] else 'FAIL'} | {c['ms']} | {reply} |")
            L.append("")
        if s.get("output"):
            L += ["```", s["output"].strip()[-4000:], "```"]
    L += ["", "## Not measured here", "",
          "- Real voice latency (microphone to first spoken word), desktop automation and the browser extension.",
          "- Real-model task success on open-ended requests (only the smoke test's few live cases call a model).",
          "- The fine-tuned translator and Laya models (off by default; see training/ and evals/model_bakeoff.py)."]
    return "\n".join(L) + "\n"


def to_html(rep: dict, md: str) -> str:
    color = {"pass": "#1a7f37", "fail": "#cf222e", "skipped": "#9a6700", "info": "#57606a"}
    rows = "".join(
        f"<tr><td>{html.escape(s['name'])}</td><td><b style='color:{color[s['status']]}'>{ICON[s['status']]}</b></td>"
        f"<td>{html.escape(fmt_metrics(s['metrics']))}</td><td style='text-align:right'>{s.get('seconds', 0):.0f} s</td></tr>"
        for s in rep["steps"][1:])
    goal_rows = "".join(
        f"<tr><td>{html.escape(g['goal'])}</td><td>{html.escape(g['target'])}</td><td>{html.escape(g['value'] or 'n/a')}</td>"
        f"<td>{'yes' if g['met'] else 'no' if g['met'] is False else 'n/a'}</td></tr>" for g in rep["goals"])
    details = "".join(
        f"<details{' open' if s['status'] == 'fail' else ''}><summary><b>{html.escape(s['name'])}</b>: "
        f"<span style='color:{color[s['status']]}'>{ICON[s['status']]}</span></summary>"
        + (f"<p><code>{html.escape(s['cmd'])}</code> (exit {s.get('code')}, {s.get('seconds', 0):.0f} s)</p>" if s.get("cmd") else "")
        + (f"<pre>{html.escape(s['table'])}</pre>" if s.get("table") else "")
        + (f"<pre>{html.escape(s['output'].strip()[-4000:])}</pre>" if s.get("output") else "") + "</details>"
        for s in rep["steps"][1:])
    env = rep["steps"][0]["metrics"]
    overall_c = color["pass" if rep["overall"] == "pass" else "fail"]
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><title>Flexie full report {rep['started']}</title>
<style>body{{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#1f2328}}
table{{border-collapse:collapse;width:100%;margin:.5rem 0 1.5rem}}td,th{{border-bottom:1px solid #d0d7de;padding:.4rem .6rem;
text-align:left;vertical-align:top}}th{{background:#f6f8fa}}pre{{background:#f6f8fa;padding:.8rem;overflow:auto;font-size:12.5px}}
details{{margin:.4rem 0;padding:.3rem .6rem;border:1px solid #d0d7de;border-radius:6px}}h1{{margin-bottom:.2rem}}
.muted{{color:#57606a}}</style></head><body>
<h1>Flexie full report</h1><p class="muted">{rep['started']} &middot; Python {html.escape(env['python'])} &middot;
branch <code>{html.escape(env['branch'])}</code> &middot; {html.escape(env['commit'])}</p>
<p style="font-size:1.2rem">Overall: <b style="color:{overall_c}">{rep['overall'].upper()}</b>
({rep['passed']} passed, {rep['failed']} failed, {rep['skipped']} skipped, {rep['seconds']:.0f} s)</p>
<h2>Summary</h2><table><tr><th>Check</th><th>Result</th><th>Key numbers</th><th>Time</th></tr>{rows}</table>
<h2>Goals not yet gating</h2><p class="muted">Targets from docs/UPGRADE_CHECKLIST.md. Reported, never failed on.</p>
<table><tr><th>Goal</th><th>Target</th><th>Now</th><th>Met</th></tr>{goal_rows}</table>
{extra_html(rep)}
<h2>Details</h2>{details}
<p class="muted">Not measured here: real voice latency, desktop automation, the browser extension, real-model task success
on open-ended requests, the fine-tuned translator and Laya models.</p></body></html>"""


# ------------------------------------------------------------------------------------------------ main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run every Flexie check and write one report.")
    ap.add_argument("--level", choices=LEVELS, default="quick", help="quick (default), standard or stress")
    ap.add_argument("--tests", action="store_true", help="add the pytest suite to the quick level")
    ap.add_argument("--live", action="store_true", help="features and smoke cases that need the internet / AI (uses keys)")
    ap.add_argument("--quick", action="store_true", help="shorter latency benchmark")
    ap.add_argument("--skip", default="", help="comma list: doctor,lint,modules,matrix,tests,routing,paraphrase,agent,"
                                               "hard,injection,learning,security,smoke,bench,stress")
    ap.add_argument("--output-dir", type=Path, default=RESULTS)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    skip = {s.strip() for s in a.skip.split(",") if s.strip()}
    deep = a.level in ("standard", "stress")
    plan = [("doctor", step_doctor), ("lint", step_lint), ("modules", step_modules),
            ("matrix", lambda: step_matrix(a.live)),
            ("tests", lambda: step_tests(coverage=deep)), ("routing", step_routing),
            ("paraphrase", step_paraphrase), ("agent", step_agent), ("hard", step_hard), ("injection", step_injection),
            ("learning", step_learning), ("security", step_security), ("smoke", lambda: step_smoke(a.live)),
            ("bench", lambda: step_bench(a.quick)),
            ("stress", lambda: step_stress("stress" if a.level == "stress" else "standard"))]
    if not deep and not a.tests:
        skip.add("tests")
    if not deep:
        skip.update({"bench", "stress"})
    started = dt.datetime.now()
    t0 = time.perf_counter()
    steps = [step_environment()]
    for key, fn in plan:
        if key in skip:
            continue
        print(f"running {key} ...", flush=True)
        s = fn()
        steps.append(s)
        print(f"  {ICON[s['status']]}  {s['name']}: {fmt_metrics(s['metrics'])}", flush=True)
    rep = {"started": started.strftime("%Y-%m-%d %H:%M"), "seconds": time.perf_counter() - t0, "steps": steps}
    counted = steps[1:]
    rep["passed"] = sum(s["status"] == "pass" for s in counted)
    rep["failed"] = sum(s["status"] == "fail" for s in counted)
    rep["skipped"] = sum(s["status"] == "skipped" for s in counted)
    rep["overall"] = "fail" if rep["failed"] else "pass"
    rep["goals"] = goals(steps)
    rep["level"], rep["live"] = a.level, a.live
    rep["advice"] = recommendations(rep)

    a.output_dir.mkdir(parents=True, exist_ok=True)
    stamp = started.strftime("%Y%m%d-%H%M%S")
    md = to_markdown(rep)
    paths = {ext: a.output_dir / f"report-{stamp}.{ext}" for ext in ("md", "html", "json")}
    paths["md"].write_text(md, encoding="utf-8")
    paths["html"].write_text(to_html(rep, md), encoding="utf-8")
    paths["json"].write_text(json.dumps(rep, indent=2, default=str), encoding="utf-8")
    print(f"\nOverall {rep['overall'].upper()}: {rep['passed']} passed, {rep['failed']} failed, {rep['skipped']} skipped "
          f"in {rep['seconds']:.0f} s")
    for g in rep["goals"]:
        print(f"  goal {g['goal']:22} {g['target']:>8}  now {g['value'] or 'n/a'}")
    print("\nWhat to add next:")
    for i, x in enumerate(rep["advice"][:12], 1):
        print(f"  {i}. {x[:220]}")
    print("Report:", *(str(p) for p in paths.values()), sep="\n  ")
    return 1 if rep["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
