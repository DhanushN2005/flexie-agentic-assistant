"""Module health: does every Python module import, how long does it take, and how much of it do the tests cover.

  python -m evals.module_health                  # import every module of core/, engines/, interface/, utils/... (sandbox)
  python -m evals.module_health --coverage FILE  # summarise a coverage JSON (pytest --cov ... --cov-report=json:FILE)

Imports run inside the eval sandbox (evals/sandbox.py), so a module that does something when imported cannot touch
the machine. A module that fails to import is a FAIL: its feature cannot work. One that takes longer than
SLOW_IMPORT_MS is listed, because start-up time is the sum of them.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PACKAGES = ("core", "engines", "interface", "utils", "agents", "adapters", "context", "recovery", "sandbox", "sdd",
            "tools", "verification", "voice")
SLOW_IMPORT_MS = 500
# Loaded only by the desktop HUD process (PyQt6), never on the core's start-up path: listed, not counted as slow.
GUI_ONLY = {"interface.orb_v2", "interface.orb_variants", "interface.ui_extras"}
# Scripts that run (or start a server) when imported: checked for syntax only.
SCRIPT_ONLY = {"interface.ui", "interface.api_server", "interface.web_ui_bridge", "interface.mobile_gateway",
               "tools.gen_architecture"}


def module_names(base: Path) -> list[str]:
    names = []
    for pkg in PACKAGES:
        for p in sorted((base / pkg).rglob("*.py")):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(base).with_suffix("")
            parts = list(rel.parts)
            if parts[-1] == "__init__":
                parts = parts[:-1]
            names.append(".".join(parts))
    return names


def inside(timeout: float) -> int:
    from evals import sandbox
    sandbox.install_guards(live=False)
    import logging
    logging.disable(logging.CRITICAL)
    base = Path.cwd()
    rows = []
    for name in module_names(base):
        if name in SCRIPT_ONLY:
            path = base / (name.replace(".", "/") + ".py")
            try:
                compile(path.read_text(encoding="utf-8"), str(path), "exec")
                rows.append({"module": name, "ok": True, "ms": 0, "note": "script: syntax checked only"})
            except SyntaxError as e:
                rows.append({"module": name, "ok": False, "ms": 0, "error": f"SyntaxError: {e}"})
            continue
        box = {}

        def work(n=name, box=box):
            try:
                importlib.import_module(n)
            except BaseException as e:  # noqa: BLE001 - a module may even raise SystemExit
                box["error"] = f"{type(e).__name__}: {e}"[:240]
        t = time.perf_counter()
        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(timeout)
        ms = round((time.perf_counter() - t) * 1000, 1)
        if th.is_alive():
            rows.append({"module": name, "ok": False, "ms": ms, "error": f"import still running after {timeout:.0f} s"})
        else:
            rows.append({"module": name, "ok": "error" not in box, "ms": ms, **({"error": box["error"]} if box else {})})
    print("MODULES_JSON " + json.dumps(rows), flush=True)
    sys.stdout.flush()
    import os
    os._exit(0)


def run(timeout: float = 20.0) -> dict:
    """Import sweep in a sandbox. Never raises."""
    from evals import sandbox
    root = sandbox.create(live=False)
    try:
        try:
            p = sandbox.run_inside(root, "evals.module_health", ["--timeout", str(timeout)], False, timeout=1800)
            out = p.stdout + p.stderr
        except Exception as e:  # noqa: BLE001
            out = f"[sandbox run failed: {type(e).__name__}: {e}]"
    finally:
        sandbox.remove(root)
    line = next((ln for ln in out.splitlines() if ln.startswith("MODULES_JSON ")), None)
    if not line:
        return {"complete": False, "modules": 0, "failed": [], "slow": [], "tail": out[-3000:]}
    rows = json.loads(line[13:])
    failed = [r for r in rows if not r["ok"]]
    slow = sorted((r for r in rows if r["ok"] and r["ms"] >= SLOW_IMPORT_MS and r["module"] not in GUI_ONLY),
                  key=lambda r: -r["ms"])
    by_pkg: dict[str, list] = {}
    for r in rows:
        by_pkg.setdefault(r["module"].split(".")[0], []).append(r)
    packages = {k: {"modules": len(v), "failed": sum(not r["ok"] for r in v)} for k, v in by_pkg.items()}
    return {"complete": True, "modules": len(rows), "imported": len(rows) - len(failed), "failed": failed,
            "slow": slow[:15], "packages": packages}


def coverage_summary(path: str | Path, worst: int = 20) -> dict:
    """Per-package and per-file line coverage from a coverage.py JSON report."""
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    files = []
    pkgs: dict[str, list[int]] = {}
    for fname, info in data.get("files", {}).items():
        s = info.get("summary", {})
        stmts, covered = s.get("num_statements", 0), s.get("covered_lines", 0)
        if not stmts:
            continue
        rel = fname.replace("\\", "/")
        files.append({"file": rel, "statements": stmts, "percent": round(100 * covered / stmts, 1)})
        acc = pkgs.setdefault(rel.split("/")[0], [0, 0])
        acc[0] += stmts
        acc[1] += covered
    total = data.get("totals", {}).get("percent_covered")
    big_and_weak = sorted((f for f in files if f["statements"] >= 80), key=lambda f: (f["percent"], -f["statements"]))
    return {"total_percent": round(total, 1) if total is not None else None,
            "packages": {k: round(100 * c / s, 1) for k, (s, c) in sorted(pkgs.items()) if s},
            "least_covered": big_and_weak[:worst], "files": len(files)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--timeout", type=float, default=20.0)
    ap.add_argument("--coverage", default="", help="summarise this coverage JSON instead")
    ap.add_argument("--inside", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.inside:
        return inside(a.timeout)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass
    if a.coverage:
        s = coverage_summary(a.coverage)
        print(f"total {s['total_percent']}% over {s['files']} files; by package: {s['packages']}")
        for f in s["least_covered"]:
            print(f"  {f['percent']:5.1f}%  {f['statements']:5} lines  {f['file']}")
        return 0
    r = run(a.timeout)
    if not r["complete"]:
        print("Import sweep did not finish:\n" + r["tail"])
        return 1
    print(f"{r['imported']}/{r['modules']} modules import; by package: {r['packages']}")
    for f in r["failed"]:
        print(f"  FAIL {f['module']}: {f.get('error')}")
    for s in r["slow"]:
        print(f"  slow {s['ms']:7.0f} ms  {s['module']}")
    return 1 if r["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
