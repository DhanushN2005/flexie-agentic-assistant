"""Full Flexie report: every check in one run, written as Markdown, HTML and JSON.

  python -m evals.full_report                 # health, lint, all evals, latency, security, local smoke (~3-5 min)
  python -m evals.full_report --tests         # + the whole pytest suite (adds ~10-20 min)
  python -m evals.full_report --live          # + smoke cases that call a cloud model (uses your API keys)
  python -m evals.full_report --quick         # shorter latency benchmark
  python -m evals.full_report --skip security,bench

Writes evals/results/report-<timestamp>.md / .html / .json and prints a summary table. Exit code 1 when a gate fails.

Gates are the pass/fail rules each eval already enforces (its own exit code). "Goals" are the targets from
docs/UPGRADE_CHECKLIST.md that Flexie does not meet yet: they are reported, never failed on, so the report shows the
distance to them honestly instead of hiding it.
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


def step_tests() -> dict:
    r = run([PY, "-m", "pytest", "tests", "-p", "no:cacheprovider", "-o", "addopts=", "-q", "-rfE"], 3600)
    last = [ln for ln in r["output"].splitlines() if re.search(r"\d+ (passed|failed)", ln)]
    line = last[-1] if last else ""
    get = lambda w: int(m.group(1)) if (m := re.search(rf"(\d+) {w}", line)) else 0  # noqa: E731
    metrics = {"passed": get("passed"), "failed": get("failed"), "errors": get("error"), "skipped": get("skipped")}
    failures = [ln for ln in r["output"].splitlines() if ln.startswith(("FAILED", "ERROR"))]
    r["output"] = "\n".join(failures[:50] + [line])
    status = "pass" if r["code"] == 0 and metrics["passed"] else "fail"
    return {"name": "Unit tests (pytest)", "status": status, "metrics": metrics, **r}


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


# ------------------------------------------------------------------------------------------------ writing
ICON = {"pass": "PASS", "fail": "FAIL", "skipped": "SKIP", "info": "INFO"}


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
<h2>Details</h2>{details}
<p class="muted">Not measured here: real voice latency, desktop automation, the browser extension, real-model task success
on open-ended requests, the fine-tuned translator and Laya models.</p></body></html>"""


# ------------------------------------------------------------------------------------------------ main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Run every Flexie check and write one report.")
    ap.add_argument("--tests", action="store_true", help="also run the whole pytest suite (slow)")
    ap.add_argument("--live", action="store_true", help="smoke cases that call a cloud model (uses API keys)")
    ap.add_argument("--quick", action="store_true", help="shorter latency benchmark")
    ap.add_argument("--skip", default="", help="comma list: doctor,lint,routing,paraphrase,agent,hard,injection,"
                                               "learning,bench,security,smoke")
    ap.add_argument("--output-dir", type=Path, default=RESULTS)
    a = ap.parse_args(argv)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    skip = {s.strip() for s in a.skip.split(",") if s.strip()}
    plan = [("doctor", step_doctor), ("lint", step_lint), ("tests", step_tests), ("routing", step_routing),
            ("paraphrase", step_paraphrase), ("agent", step_agent), ("hard", step_hard), ("injection", step_injection),
            ("learning", step_learning), ("security", step_security), ("smoke", lambda: step_smoke(a.live)),
            ("bench", lambda: step_bench(a.quick))]
    if not a.tests:
        skip.add("tests")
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
    print("Report:", *(str(p) for p in paths.values()), sep="\n  ")
    return 1 if rep["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
