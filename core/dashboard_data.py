"""Data for the dashboard's pages: builds, memory, usage & cost, routines, timeline and 3D models.

Every function reads Flexie's own stores (nothing is downloaded or sent anywhere) and returns plain JSON-able
data. Failures degrade to an empty section with a short "note", never to an exception: a page that cannot load
one section must still render the rest.
"""
from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime

logger = logging.getLogger("Flexie.DashboardData")


def _safe(fn):
    def wrapper(*a, **k):
        try:
            return fn(*a, **k)
        except Exception as e:  # noqa: BLE001
            logger.debug("dashboard section %s failed: %s", fn.__name__, e)
            return {"items": [], "note": f"Couldn't load this section ({type(e).__name__})."}
    wrapper.__name__ = fn.__name__
    return wrapper


# ------------------------------------------------------------------ builds
@_safe
def builds(orch=None) -> dict:
    """Read-only: the job and run files are read directly. Starting the job / coding-agent managers here would run
    their crash recovery (marking live runs "interrupted") when this is called from the dashboard's own process."""
    items = []
    try:
        from core.jobs.store import JobStore
        from utils.config import Config
        jobs_dir = getattr(Config, "JOBS_DIR", None) or os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "workspace", ".flexie_jobs")
        for job in JobStore(jobs_dir).list_all():
            done = sum(1 for p in job.phase_list if getattr(p, "status", "") == "done")
            items.append({
                "kind": "flexie", "id": job.id, "title": job.title, "status": str(getattr(job.status, "value", job.status)),
                "phases": [{"name": p.name, "status": p.status} for p in job.phase_list],
                "progress": round(done / max(1, len(job.phase_list)), 2), "folder": job.workspace_path or "",
                "error": (job.error or "")[:600], "request": (job.request_text or "")[:600],
                "started": job.created_at, "updated": job.updated_at, "tokens": getattr(job, "tokens_used", 0),
            })
    except Exception as e:  # noqa: BLE001
        logger.debug("builds: flexie jobs unavailable: %s", e)
    try:
        from core import coding_agents as ca
        root = os.getenv("FLEXIE_CODING_AGENT_ROOT") or ca.data_file(os.path.join("workspace", "agent_projects"))
        path = os.path.join(root, ca.CodingAgentManager.STORE_NAME)
        runs = []
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as fh:
                runs = json.load(fh)
        for r in runs if isinstance(runs, list) else []:
            if not isinstance(r, dict):
                continue
            title = r.get("title") or ca.short_title(str(r.get("task", "")))
            items.append({
                "kind": "agent", "id": r.get("id"), "title": title, "status": r.get("status", ""),
                "agent": r.get("label", r.get("agent_key", "")), "folder": r.get("cwd", ""), "files": r.get("files", 0),
                "error": str(r.get("error") or "")[:600], "brief": str(r.get("task") or "")[:2600],
                "summary": str(r.get("summary") or "")[:600], "activity": r.get("activity", ""),
                "steps": r.get("tool_calls", 0), "started": r.get("started") or 0, "updated": r.get("finished") or r.get("started") or 0,
            })
    except Exception as e:  # noqa: BLE001
        logger.debug("builds: coding agent runs unavailable: %s", e)

    def ts(v):
        if isinstance(v, (int, float)):
            return float(v)
        try:
            return datetime.fromisoformat(str(v)).timestamp()
        except ValueError:
            return 0.0
    for it in items:
        it["started"], it["updated"] = ts(it.get("started")), ts(it.get("updated"))
    items.sort(key=lambda x: x["started"], reverse=True)
    return {"items": items[:60]}


def job_resume(orch, job_id: str) -> tuple[bool, str]:
    """Resume THIS build (the dashboard card's), not just the latest one."""
    from core.jobs.handler import job_manager_for
    mgr = job_manager_for(orch)
    job = mgr.get_latest_job(job_id)
    if job is None:
        return False, "That build isn't on record any more."
    if mgr.is_job_live(job.id):
        return False, f"'{job.title}' is already running."
    ok = mgr.resume_job(job.id)
    if ok:
        orch.speak(f"Resuming {job.title}.")
        return True, f"Resuming {job.title}."
    return False, (mgr.get_latest_job(job.id).error or "It can't be resumed (finished, or the retry limit was reached).")[:240]


def _best_bug_report(job) -> str:
    """The most useful error in the build's history: a missing package first, then any real failure; never an
    earlier repair's own "made no changes" note (that sent the next repair in circles)."""
    import re as _re
    errors = [str(job.error or "")] + [str(getattr(p, "error", "") or "") for p in reversed(getattr(job, "phase_list", []))]
    errors = [e.strip() for e in errors if e and e.strip() and not e.strip().startswith("Repair made no changes")]
    for e in errors:
        if _re.search(r"ModuleNotFoundError|No module named|Cannot find module", e):
            return e
    return errors[0] if errors else "The app does not work correctly. Find and fix the problems so it starts and its tests pass."


def job_fix(orch, job_id: str) -> tuple[bool, str]:
    """A repair pass on THIS build, using its own last error as the bug report."""
    from core.jobs.handler import job_manager_for
    mgr = job_manager_for(orch)
    job = mgr.get_latest_job(job_id)
    if job is None:
        return False, "That build isn't on record any more."
    if mgr.is_job_live(job.id):
        return False, f"'{job.title}' is still running; fix it once it stops."
    report = _best_bug_report(job)
    if mgr.debug_job(report[:4000], job_id=job.id):
        orch.speak(f"Running a repair pass on {job.title}.")
        return True, f"Repairing {job.title}."
    return False, "Couldn't start a repair for that build."


def agent_continue(orch, run_id: str) -> tuple[bool, str]:
    """Send a coding-agent project back to its agent, in the same folder (it resumes its own session)."""
    from core import coding_agents as ca
    from core.handlers.coding_agent import _follow_up
    mgr = ca.CodingAgentManager.get_instance()
    run = mgr.get(run_id)
    if run is None:
        return False, "That agent run isn't on record any more."
    if mgr.active_run() is not None:
        return False, "A coding agent is already working; wait for it to finish."
    _follow_up(orch, mgr, run, "Continue where you stopped and finish the task. Then check that it runs, "
                                "and update the README with how to run it.", [])
    return True, f"Sent {ca.run_title(run)} back to {run.label}."


# ------------------------------------------------------------------ memory
_MEM_CATS = ("FACTS", "PREFERENCES", "TASKS", "WORKSPACE")


@_safe
def memory(orch=None) -> dict:
    mm = getattr(orch, "memory_manager", None)
    if mm is None:
        from core.memory_manager import MemoryManager
        mm = MemoryManager()
    from core.memory_manager import MemoryCategory
    items = []
    for name in _MEM_CATS:
        for e in mm.get_by_category(getattr(MemoryCategory, name)):
            items.append({"key": e.key, "value": str(e.value)[:500], "category": name.lower(), "source": e.source,
                          "importance": round(float(e.importance), 2), "updated": e.timestamp})
    items.sort(key=lambda x: x["updated"], reverse=True)
    return {"items": items[:400]}


def memory_edit(orch, key: str, value: str) -> tuple[bool, str]:
    mm = getattr(orch, "memory_manager", None)
    if mm is None or not key or not str(value).strip():
        return False, "Nothing to save."
    old = mm.recall(key)
    if old is None:
        return False, "That memory no longer exists."
    mm.remember(key, str(value).strip()[:2000], category=old.category, source="user",
                importance=max(old.importance, 0.6))
    return True, "Saved."


def memory_delete(orch, key: str) -> tuple[bool, str]:
    mm = getattr(orch, "memory_manager", None)
    if mm is None or not key:
        return False, "Nothing to delete."
    return (True, "Forgotten.") if mm.forget(key) else (False, "That memory no longer exists.")


# ------------------------------------------------------------------ usage & cost
@_safe
def usage(orch=None, days: int = 14) -> dict:
    from core.telemetry.store import TelemetryStore
    store = TelemetryStore()
    since = time.time() - days * 86400
    rows = store._rows(since=since)
    per_day: dict[str, dict] = {}
    per_provider: dict[str, dict] = {}
    per_model: dict[str, dict] = {}
    rate_limits = 0
    for r in rows:
        d = datetime.fromtimestamp(r["timestamp"]).strftime("%Y-%m-%d")
        meta = {}
        try:
            meta = json.loads(r["metadata"] or "{}")
        except (ValueError, TypeError):
            pass
        failed = bool(meta.get("failed") or meta.get("error"))
        if failed and "429" in str(meta.get("error", "")) or "rate" in str(meta.get("error", "")).lower():
            rate_limits += 1
        for bucket, key in ((per_day, d), (per_provider, r["engine"] or "unknown"), (per_model, r["model_id"] or "unknown")):
            s = bucket.setdefault(key, {"calls": 0, "failed": 0, "tokens": 0, "cost": 0.0, "latency": 0.0})
            if failed:
                s["failed"] += 1
                continue
            s["calls"] += 1
            s["tokens"] += int(r["total_tokens"] or 0)
            s["cost"] += float(r["cost_usd"] or 0.0)
            s["latency"] += float(r["latency_seconds"] or 0.0)
    for bucket in (per_day, per_provider, per_model):
        for s in bucket.values():
            s["cost"] = round(s["cost"], 5)
            s["avg_latency"] = round(s["latency"] / s["calls"], 2) if s["calls"] else 0.0
            del s["latency"]
    days_list = []
    for i in range(days - 1, -1, -1):
        d = datetime.fromtimestamp(time.time() - i * 86400).strftime("%Y-%m-%d")
        days_list.append({"day": d, **per_day.get(d, {"calls": 0, "failed": 0, "tokens": 0, "cost": 0.0, "avg_latency": 0.0})})
    total = {k: sum(x[k] for x in days_list) for k in ("calls", "failed", "tokens")}
    total["cost"] = round(sum(x["cost"] for x in days_list), 4)
    return {"days": days_list, "providers": per_provider, "models": per_model, "total": total,
            "rate_limits": rate_limits, "items": []}


# ------------------------------------------------------------------ routines
@_safe
def routines(orch=None) -> dict:
    from core.features import routines as rt
    items = []
    for name, (steps, builtin) in rt.all_routines(orch).items():
        items.append({"name": name, "steps": list(steps), "builtin": bool(builtin)})
    schedules = []
    try:
        from core import scheduler
        for s in scheduler.list_all() if hasattr(scheduler, "list_all") else []:
            schedules.append(s if isinstance(s, dict) else str(s))
    except Exception as e:  # noqa: BLE001
        logger.debug("routines: schedules unavailable: %s", e)
    items.sort(key=lambda x: (x["builtin"], x["name"]))
    return {"items": items, "schedules": schedules}


def routine_save(orch, name: str, steps: list) -> tuple[bool, str]:
    from core.features import routines as rt
    name = " ".join(str(name or "").split()).lower()[:40]
    clean = [" ".join(str(s).split())[:200] for s in (steps or []) if str(s).strip()][:25]
    if not name or not clean:
        return False, "A routine needs a name and at least one step."
    if name in rt.builtin_routines(orch):
        return False, "That's a built-in routine name; pick another."
    from core.danger_gate import DangerGate
    risky = [s for s in clean if DangerGate().detect(s)]
    if risky:
        return False, f"For safety, routines can't contain risky steps like '{risky[0]}'."
    data = rt.load()
    data[name] = clean
    return (True, "Saved.") if rt.save(data) else (False, "Couldn't write the routines file.")


def routine_delete(orch, name: str) -> tuple[bool, str]:
    from core.features import routines as rt
    data = rt.load()
    name = " ".join(str(name or "").split()).lower()
    if name not in data:
        return False, "Only your own routines can be deleted."
    del data[name]
    return (True, "Deleted.") if rt.save(data) else (False, "Couldn't write the routines file.")


# ------------------------------------------------------------------ timeline
@_safe
def timeline(orch=None, limit: int = 300) -> dict:
    from core.security.audit_log import default_log
    log = default_log()
    items = []
    for e in log.entries(limit=limit):
        items.append({"ts": e.get("ts", ""), "action": str(e.get("action", ""))[:200], "source": e.get("source", ""),
                      "result": e.get("result", ""), "kind": e.get("kind") or e.get("category") or "",
                      "detail": str(e.get("detail") or "")[:200]})
    items.reverse()
    check = log.verify_chain()
    return {"items": items, "intact": bool(check), "note": getattr(check, "reason", "") or ""}


# ------------------------------------------------------------------ 3D models
def _thumb_svg(obj_path: str, max_tris: int = 1200) -> str:
    """A small shaded isometric picture of an OBJ, as a data: URI SVG (filled triangles drawn back to front)."""
    import base64
    import math
    colors: dict[str, tuple[int, int, int]] = {}
    mtl = os.path.splitext(obj_path)[0] + ".mtl"
    cur = None
    if os.path.isfile(mtl):
        for line in open(mtl, encoding="utf-8", errors="ignore"):
            bits = line.split()
            if bits[:1] == ["newmtl"] and len(bits) > 1:
                cur = bits[1]
            elif bits[:1] == ["Kd"] and cur and len(bits) >= 4:
                try:
                    colors[cur] = tuple(max(0, min(255, int(float(x) * 255))) for x in bits[1:4])
                except ValueError:
                    pass
    verts: list[tuple[float, float, float]] = []
    faces: list[tuple[list[int], tuple[int, int, int]]] = []
    color = (143, 180, 255)
    with open(obj_path, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            if line.startswith("usemtl "):
                color = colors.get(line.split()[1] if len(line.split()) > 1 else "", (143, 180, 255))
            elif line.startswith("v "):
                try:
                    verts.append(tuple(float(v) for v in line.split()[1:4]))
                except ValueError:
                    verts.append((0.0, 0.0, 0.0))
            elif line.startswith("f "):
                try:
                    idx = [int(t.split("/")[0]) for t in line.split()[1:]]
                except ValueError:
                    continue
                idx = [i - 1 if i > 0 else len(verts) + i for i in idx]
                for k in range(1, len(idx) - 1):                       # fan into triangles
                    faces.append(([idx[0], idx[k], idx[k + 1]], color))
    if not verts or not faces:
        return ""
    ya, xa = math.radians(-35), math.radians(25)                         # isometric-ish view
    cy, sy, cx, sx = math.cos(ya), math.sin(ya), math.cos(xa), math.sin(xa)

    def rot(v):
        x, y, z = v
        x, z = x * cy + z * sy, -x * sy + z * cy
        y, z = y * cx - z * sx, y * sx + z * cx
        return x, y, z
    rv = [rot(v) for v in verts]
    light = (0.35, 0.8, -0.5)
    tris = []
    for (a, b, c), col in faces:
        if max(a, b, c) >= len(rv):
            continue
        p0, p1, p2 = rv[a], rv[b], rv[c]
        ux, uy, uz = p1[0] - p0[0], p1[1] - p0[1], p1[2] - p0[2]
        vx, vy, vz = p2[0] - p0[0], p2[1] - p0[1], p2[2] - p0[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        ln = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        shade = 0.45 + 0.55 * abs((nx * light[0] + ny * light[1] + nz * light[2]) / ln)
        area = abs((p1[0] - p0[0]) * (p2[1] - p0[1]) - (p2[0] - p0[0]) * (p1[1] - p0[1]))
        tris.append(((p0[2] + p1[2] + p2[2]) / 3, area, (p0, p1, p2), tuple(int(ch * shade) for ch in col)))
    if len(tris) > max_tris:
        tris = sorted(tris, key=lambda t: -t[1])[:max_tris]                # keep the triangles you can see most of
    xs = [p[0] for t in tris for p in t[2]]
    ys = [p[1] for t in tris for p in t[2]]
    w, h = (max(xs) - min(xs)) or 1.0, (max(ys) - min(ys)) or 1.0
    s = 104.0 / max(w, h)
    ox, oy = 8 + (104 - w * s) / 2, 8 + (104 - h * s) / 2
    tris.sort(key=lambda t: t[0], reverse=True)                            # far first
    polys = "".join(
        '<polygon points="' + " ".join(f"{ox + (p[0] - min(xs)) * s:.1f},{120 - oy - (p[1] - min(ys)) * s:.1f}" for p in t[2])
        + f'" fill="rgb({t[3][0]},{t[3][1]},{t[3][2]})"/>' for t in tris)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 120 120"><rect width="120" height="120" fill="#0b1630"/>'
           f'<g stroke-width="0.3" stroke-linejoin="round">{polys}</g></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(svg.encode()).decode()


@_safe
def models3d(orch=None) -> dict:
    from core import modeling3d as m3d
    folder = m3d.output_dir()
    items = []
    if os.path.isdir(folder):
        for name in os.listdir(folder):
            if not name.lower().endswith(".obj"):
                continue
            path = os.path.join(folder, name)
            base = os.path.splitext(path)[0]
            parts = 0
            design = base + ".json"
            if os.path.isfile(design):
                try:
                    with open(design, encoding="utf-8") as fh:
                        d = json.load(fh)
                    parts = len((d.get("spec") or d).get("parts", []))
                except (OSError, ValueError):
                    parts = 0
            try:
                thumb = _thumb_svg(path)
            except OSError:
                thumb = ""
            items.append({"name": os.path.splitext(name)[0], "obj": path, "html": base + ".html" if os.path.isfile(base + ".html") else "",
                          "stl": base + ".stl" if os.path.isfile(base + ".stl") else "", "parts": parts,
                          "updated": os.path.getmtime(path), "thumb": thumb})
    items.sort(key=lambda x: x["updated"], reverse=True)
    return {"items": items[:80], "folder": folder}


# ------------------------------------------------------------------ chat history
@_safe
def chat(orch=None, limit: int = 400) -> dict:
    """The conversation as Flexie stored it (you and Flexie), oldest first, read-only."""
    import sqlite3

    from utils.config import Config
    db = getattr(Config, "DB_NAME", "")
    if not db or not os.path.isfile(db):
        return {"items": [], "note": "No conversation saved yet."}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
    try:
        rows = con.execute("SELECT id, role, content, ts FROM chat_history ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    finally:
        con.close()
    me = str(getattr(Config, "USER_NAME", "") or "").lower()
    items = [{"id": r[0], "who": "flexie" if str(r[1]).lower() == "flexie" else ("you" if str(r[1]).lower() in (me, "user", "you") else "you"),
              "text": str(r[2] or "")[:6000], "ts": str(r[3] or "")} for r in reversed(rows)]
    return {"items": items}


# ------------------------------------------------------------------ one build: phases, log, files
_SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", ".mypy_cache", "dist", "build",
              ".next", ".idea", ".vscode", ".ruff_cache"}
_TEXT_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".html", ".htm", ".css", ".json", ".md", ".txt", ".toml", ".cfg",
             ".ini", ".yml", ".yaml", ".sql", ".sh", ".bat", ".ps1", ".env.example", ".gitignore", ".java", ".go",
             ".rs", ".c", ".cpp", ".h", ".cs", ".php", ".rb", ".kt", ".swift", ".vue", ".svelte", ".xml", ".csv"}
MAX_VIEW_BYTES = 200_000


def _find_build(job_id: str) -> dict | None:
    for b in builds().get("items", []):
        if str(b.get("id")) == str(job_id):
            return b
    return None


def _list_files(folder: str, cap: int = 400) -> list[dict]:
    out = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = sorted(d for d in dirs if d not in _SKIP_DIRS and not d.startswith("."))
        for f in sorted(files):
            p = os.path.join(root, f)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append({"path": os.path.relpath(p, folder).replace("\\", "/"), "size": st.st_size, "mtime": st.st_mtime})
            if len(out) >= cap:
                return out
    return out


@_safe
def build_detail(orch=None, id: str = "") -> dict:  # noqa: A002 - the query parameter's name
    b = _find_build(id)
    if b is None:
        return {"items": [], "note": "That build isn't on record any more."}
    folder = b.get("folder") or ""
    out = {"build": b, "items": [], "log": [], "folder_exists": bool(folder and os.path.isdir(folder))}
    if b["kind"] == "flexie":
        try:
            from core.jobs.store import JobStore
            from utils.config import Config
            jobs_dir = getattr(Config, "JOBS_DIR", None) or os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "workspace", ".flexie_jobs")
            job = JobStore(jobs_dir).load(id)
            for i, p in enumerate(job.phase_list if job else []):
                out["log"].append({"n": i + 1, "phase": p.name, "status": p.status,
                                   "output": str(getattr(p, "output", "") or "")[-3000:],
                                   "error": str(getattr(p, "error", "") or "")[-3000:]})
        except Exception as e:  # noqa: BLE001
            logger.debug("build_detail log: %s", e)
    else:
        for line in (b.get("summary"), b.get("error")):
            if line:
                out["log"].append({"n": len(out["log"]) + 1, "phase": "agent", "status": b.get("status"), "output": line, "error": ""})
    if out["folder_exists"]:
        files = _list_files(folder)
        out["items"] = files
        idx = next((f["path"] for f in files if f["path"].lower() in ("index.html", "static/index.html", "public/index.html",
                                                                         "templates/index.html")), "")
        out["preview"] = idx
    return out


@_safe
def build_file(orch=None, id: str = "", path: str = "") -> dict:  # noqa: A002
    """One text file of a build, only from inside that build's own folder."""
    b = _find_build(id)
    folder = (b or {}).get("folder") or ""
    if not folder or not os.path.isdir(folder):
        return {"items": [], "note": "That build's folder is gone."}
    root = os.path.realpath(folder)
    full = os.path.realpath(os.path.join(root, path or ""))
    if os.path.commonpath([root, full]) != root or full == root:
        return {"items": [], "note": "That file is outside the project."}
    if not os.path.isfile(full):
        return {"items": [], "note": "That file isn't there any more."}
    ext = os.path.splitext(full)[1].lower() or os.path.basename(full).lower()
    if ext not in _TEXT_EXT and os.path.basename(full).lower() not in ("dockerfile", "makefile", "procfile", "readme", "license"):
        return {"items": [], "note": "Only text files can be shown here.", "path": path}
    size = os.path.getsize(full)
    with open(full, encoding="utf-8", errors="replace") as f:
        text = f.read(MAX_VIEW_BYTES)
    return {"items": [], "path": path, "size": size, "truncated": size > MAX_VIEW_BYTES, "text": text}


# ------------------------------------------------------------------ agent step timeline
@_safe
def steps(orch=None, limit: int = 60) -> dict:
    from core.ui_events import turn_log_path
    path = turn_log_path()
    if not os.path.isfile(path):
        return {"items": [], "note": "No commands recorded yet. Give Flexie a command and it shows up here."}
    items = []
    with open(path, encoding="utf-8") as f:
        for line in f.read().splitlines()[-int(limit):]:
            try:
                items.append(json.loads(line))
            except ValueError:
                continue
    items.reverse()
    return {"items": items}


# ------------------------------------------------------------------ models: live comparison + switch
@_safe
def models(orch=None) -> dict:
    from core import settings_service
    snap = settings_service.snapshot()
    use = usage(None, days=7)
    per_model, per_provider = use.get("models", {}), use.get("providers", {})
    items = []
    for p in snap.get("providers", []):
        st = per_provider.get(p["id"], {})
        mst = per_model.get(p["model"], {})
        calls, failed = st.get("calls", 0), st.get("failed", 0)
        items.append({"id": p["id"], "label": p["label"], "model": p["model"], "models": p["models"][:12],
                      "has_key": p["has_key"], "active": snap.get("active") == p["id"],
                      "calls": calls, "failed": failed,
                      "fail_rate": round(failed / (calls + failed), 3) if (calls + failed) else None,
                      "avg_latency": mst.get("avg_latency") or st.get("avg_latency") or None,
                      "cost": round(st.get("cost", 0.0), 4), "tokens": st.get("tokens", 0)})
    ol = snap.get("ollama", {})
    st = per_provider.get("ollama", {})
    if not any(i["id"] == "ollama" for i in items):
        items.append({"id": "ollama", "label": "Ollama (on this PC)", "model": ol.get("model", ""), "models": [ol.get("model", "")],
                      "has_key": True, "active": snap.get("active") == "ollama", "calls": st.get("calls", 0),
                      "failed": st.get("failed", 0), "fail_rate": None, "avg_latency": st.get("avg_latency") or None,
                      "cost": 0.0, "tokens": st.get("tokens", 0)})
    items.sort(key=lambda x: (not x["active"], not x["has_key"], -(x["calls"] or 0)))
    return {"items": items, "active": snap.get("active", "auto"), "rate_limits": use.get("rate_limits", 0)}


# ------------------------------------------------------------------ inbox: everything that needs you
@_safe
def inbox(orch=None) -> dict:
    import sqlite3

    from utils.config import Config
    items = []
    for b in builds().get("items", []):
        st = str(b.get("status", ""))
        if st in ("failed", "paused", "needs_input", "timeout", "interrupted"):
            items.append({"kind": "build", "id": b["id"], "build_kind": b["kind"], "title": b["title"],
                          "body": (b.get("error") or st)[:240], "status": st, "ts": b.get("updated") or b.get("started")})
    db = getattr(Config, "DB_NAME", "")
    if db and os.path.isfile(db):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=2)
            try:
                rows = con.execute("SELECT id, task, trigger_ts FROM reminders WHERE done=0 AND trigger_ts < ? "
                                   "ORDER BY trigger_ts LIMIT 30", (time.time() + 86400,)).fetchall()
            finally:
                con.close()
            for rid, task, at in rows:
                items.append({"kind": "reminder", "id": rid, "title": str(task)[:160],
                              "body": "overdue" if at < time.time() else "due " + datetime.fromtimestamp(at).strftime("%H:%M"),
                              "status": "overdue" if at < time.time() else "due", "ts": at})
        except sqlite3.Error as e:
            logger.debug("inbox reminders: %s", e)
    items.sort(key=lambda x: float(x.get("ts") or 0), reverse=True)
    return {"items": items}


SECTIONS = {"builds": builds, "memory": memory, "usage": usage, "routines": routines, "timeline": timeline,
            "models3d": models3d, "chat": chat, "build_detail": build_detail, "build_file": build_file,
            "steps": steps, "models": models, "inbox": inbox}
PARAMS = {"build_detail": ("id",), "build_file": ("id", "path")}      # query parameters a section accepts
