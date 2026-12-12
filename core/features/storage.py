"""Voice intent: "storage status" / "disk usage" / "what's using my space" -> a full HTML storage report.

Walks every fixed drive once (or only the drives named: "storage status of E"), then writes a self-contained
report to Documents/Flexie Reports and opens it in the browser:

    * drive cards            total / used / free per drive
    * quick wins             caches, temp files, build output and leftovers that are safe to delete, with a total
    * full breakdown         where the space goes, as non-overlapping rows (a big folder is opened up into its big
                             parts), each rated Safe to delete / Review / Keep with the reason and how to clean it
    * project folders        node_modules, venv, .next ... with how long since they were touched
    * large files            single files of 500 MB or more
    * installed apps         from the Windows uninstall list, with their size

Nothing here deletes anything: the report says what is safe and how; the user decides.
FLEXIE_STORAGE_AUTO_OPEN=0 only saves the report. FLEXIE_REPORTS_DIR moves where it is saved.
"""
from __future__ import annotations

import heapq
import html
import logging
import os
import re
import shutil
import string
import time
from dataclasses import dataclass, field

from core.feature_registry import register

logger = logging.getLogger("Flexie.Storage")

GB = 1024 ** 3
MB = 1024 ** 2

RECORD_MIN = 50 * MB            # folders smaller than this are not remembered individually
LARGE_FILE_MIN = 500 * MB
EXPAND_MIN = 1 * GB             # a folder this big is opened up into its parts in the breakdown
ROW_MIN = 250 * MB              # smallest row the breakdown shows
MAX_DEPTH = 7
INACTIVE_DAYS = 30              # a project folder untouched this long counts as inactive

_REPARSE = 0x400                # FILE_ATTRIBUTE_REPARSE_POINT: junctions and links are not followed
_DEV_DIRS = {"node_modules", ".venv", "venv", ".next", "__pycache__", ".pytest_cache", ".mypy_cache",
             ".ruff_cache", ".turbo", ".parcel-cache", ".gradle"}
_REINSTALLABLE = {"node_modules", ".venv", "venv"}

SAFE, REVIEW, KEEP = "safe", "review", "keep"
VERDICT_LABEL = {SAFE: "Safe to delete", REVIEW: "Review", KEEP: "Keep"}


# ----------------------------------------------------------------------------------------------- rules
@dataclass
class Rule:
    pattern: re.Pattern
    verdict: str
    category: str
    note: str
    stop: bool = True            # do not open this folder up any further in the breakdown


def _r(rx, verdict, category, note, stop=True):
    return Rule(re.compile(rx, re.I), verdict, category, note, stop)


# Matched against the full lower-cased path, first match wins.
RULES: list[Rule] = [
    # safe: rebuilds itself or downloads again when needed
    _r(r"\\appdata\\local\\temp$", SAFE, "Temp files", "Temporary files. Delete the contents; files in use are skipped."),
    _r(r"^[a-z]:\\windows\\temp$", SAFE, "Temp files", "Windows temporary files. Needs admin."),
    _r(r"\\softwaredistribution\\download$", SAFE, "Windows Update cache",
       "Downloaded update installers. Admin: net stop wuauserv, empty the folder, net start wuauserv."),
    _r(r"\\\$recycle\.bin$", SAFE, "Recycle Bin", "Empty the Recycle Bin."),
    _r(r"\\pip\\cache$", SAFE, "Package cache", "pip download cache: pip cache purge."),
    _r(r"\\(?:npm-cache|_cacache)$", SAFE, "Package cache", "npm download cache: npm cache clean --force."),
    _r(r"\\uv\\cache$", SAFE, "Package cache", "uv download cache: uv cache clean."),
    _r(r"\\yarn\\(?:cache|berry\\cache)$", SAFE, "Package cache", "Yarn cache: yarn cache clean."),
    _r(r"\\(?:pnpm-cache|\.pnpm-store|pnpm\\store)$", SAFE, "Package cache", "pnpm store: pnpm store prune."),
    _r(r"\\\.nuget\\packages$", SAFE, "Package cache", "NuGet cache: dotnet nuget locals all --clear."),
    _r(r"\\\.gradle\\caches$", SAFE, "Package cache", "Gradle cache; downloads again on the next build."),
    _r(r"\\(?:anaconda3|miniconda3)\\pkgs$", SAFE, "Package cache", "Conda package cache: conda clean --all."),
    _r(r"\\ms-playwright$", SAFE, "Browser binaries", "Playwright browsers; reinstall with: playwright install."),
    _r(r"\\crashdumps$", SAFE, "Crash dumps", "Old crash dumps."),
    _r(r"\\(?:inetcache|d3dscache|dxcache|glcache|shadercache|gpucache|code cache|cacheddata|cache_data|cache)$",
       SAFE, "App cache", "Cache; the app rebuilds it."),
    _r(r"^[a-z]:\\users\\[^\\]+\\\.cache$", SAFE, "Download cache",
       "Downloaded models and tools (Hugging Face and others); downloaded again if a project needs them."),
    _r(r"\\(?:\.next|__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache|\.turbo|\.parcel-cache)$", SAFE,
       "Build output", "Build or test cache; rebuilt on the next run."),
    _r(r"\\\.gradle$", SAFE, "Build output", "Gradle caches and downloaded Gradle versions; downloaded again on the next build."),
    _r(r"^[a-z]:\\windows\\(?:minidump|livekernelreports)$", SAFE, "Crash dumps", "Old crash dumps. Needs admin."),
    # keep: libraries that belong to installed apps or global tools, not to a project
    _r(r"\\appdata\\roaming\\npm\\node_modules$", KEEP, "Global npm tools",
       "Command-line tools installed with npm -g. Remove one you no longer use: npm uninstall -g <name>."),
    _r(r"\\resources\\app(?:\.asar\.unpacked)?\\node_modules$|^[a-z]:\\program files[^\\]*\\.*\\node_modules$|"
       r"\\appdata\\local\\programs\\.*\\node_modules$", KEEP, "Part of an app", "Belongs to an installed app; uninstall the app instead."),
    # review: the user's call
    _r(r"\\nvidia app\\updateframework\\ota-artifacts$", REVIEW, "Driver packages",
       "Driver packages kept by the NVIDIA App. Generally safe to delete; newer drivers download again."),
    _r(r"^[a-z]:\\esupport$", REVIEW, "Driver backups", "ASUS factory driver backups. Safe if you will not restore the factory drivers."),
    _r(r"^[a-z]:\\\$windows\.~bt$", REVIEW, "Windows upgrade leftovers",
       "Files from a Windows upgrade. Remove with Disk Cleanup > Clean up system files."),
    _r(r"\\(?:node_modules|\.venv|venv)$", REVIEW, "Project libraries",
       "Reinstallable libraries (npm install / pip install -r requirements.txt). Delete if the project is inactive."),
    _r(r"^[a-z]:\\users\\[^\\]+\\downloads$", REVIEW, "Downloads",
       "Old installers and archives usually pile up here. Check, then delete what you no longer need.", stop=False),
    _r(r"\\(?:dockerdesktopwsl|docker\\wsl)$", REVIEW, "Docker",
       "Docker images and containers. docker system prune -a, then compact the disk file (needs admin)."),
    _r(r"\\(?:\.ollama|ollama\\models)$", REVIEW, "AI models", "Local AI models. Remove unused ones: ollama list, ollama rm <name>."),
    _r(r"\\appdata\\local\\programs\\python$", REVIEW, "Python", "Python installs with globally installed packages. "
       "Uninstall unused versions, or pip uninstall big packages your projects keep in their own venv."),
    _r(r"\\appdata\\roaming\\python$", REVIEW, "Python", "Packages installed with pip --user. pip uninstall the big ones you do not use."),
    _r(r"\\appdata\\local\\programs$", REVIEW, "Apps (per user)", "Apps installed just for you. Uninstall unused ones in Settings > Apps.", stop=False),
    _r(r"\\(?:videos|screen recordings|record|recordings|captures)$", REVIEW, "Media",
       "Recordings and videos. Move them to another drive or delete what you do not need."),
    _r(r"\\steamlibrary$|\\xboxgames$|\\epic games$", REVIEW, "Games", "Uninstall games you no longer play from their launcher."),
    _r(r"^[a-z]:\\users\\[^\\]+\\(?:documents|desktop|pictures|music|onedrive[^\\]*)$", KEEP, "Personal files",
       "Your own files. Move to another drive if this one is full.", stop=False),
    # keep: system and installed software
    _r(r"^[a-z]:\\windows$", KEEP, "Windows", "The operating system. Use Disk Cleanup (cleanmgr) as admin for its own leftovers."),
    _r(r"^[a-z]:\\program files(?: \(x86\))?$", KEEP, "Installed apps", "Installed programs. Uninstall unused ones in Settings > Apps.", stop=False),
    _r(r"^[a-z]:\\program files(?: \(x86\))?\\[^\\]+$", KEEP, "Installed app", "Installed program. Uninstall it in Settings > Apps if unused."),
    _r(r"^[a-z]:\\programdata$", KEEP, "App data (shared)", "Data for installed programs.", stop=False),
    _r(r"^[a-z]:\\(?:system volume information|recovery|windowsapps|\$windows\.~ws)$", KEEP, "System",
       "Managed by Windows."),
    _r(r"^[a-z]:\\windows\.old$", SAFE, "Old Windows", "The previous Windows install. Remove it with Disk Cleanup > Clean up system files."),
]

# Large single files
FILE_RULES: list[Rule] = [
    _r(r"^[a-z]:\\pagefile\.sys$", REVIEW, "Page file",
       "Windows' overflow memory. Move it to another drive: System > About > Advanced system settings > Performance > Advanced > Virtual memory."),
    _r(r"^[a-z]:\\hiberfil\.sys$", REVIEW, "Hibernation file", "Turn hibernation off to remove it (admin): powercfg -h off."),
    _r(r"^[a-z]:\\swapfile\.sys$", KEEP, "Swap file", "Managed by Windows."),
    _r(r"^[a-z]:\\windows\\memory\.dmp$|\.dmp$", SAFE, "Crash dump", "A crash dump; only useful for debugging a crash. Needs admin for C:\\Windows."),
    _r(r"^[a-z]:\\\$windows\.~bt\\", REVIEW, "Windows upgrade leftovers", "Remove with Disk Cleanup > Clean up system files."),
    _r(r"\.vhdx?$", REVIEW, "Virtual disk", "A virtual machine or WSL/Docker disk. Clean inside it, then compact it (needs admin)."),
    _r(r"\\downloads\\.*\.(?:exe|msi|zip|7z|rar|iso|tar|gz)$", REVIEW, "Downloaded file",
       "An installer or archive in Downloads; usually safe once installed or extracted."),
    _r(r"\.(?:iso|zip|7z|rar|tar|gz)$", REVIEW, "Archive", "An archive or disk image; delete if already extracted or installed."),
    _r(r"^(?!.*\\appdata\\).*\.(?:exe|msi)$", REVIEW, "Installer", "An installer; safe to delete once the app is installed."),
    _r(r"\.(?:mp4|mkv|mov|avi|webm)$", REVIEW, "Video", "A video file; move or delete if not needed."),
    _r(r"\.(?:gguf|safetensors|bin|pt|pth|ckpt|onnx)$", REVIEW, "AI model file", "A model file; delete if no project uses it."),
]


def classify(path: str, is_file: bool = False) -> Rule | None:
    p = path.lower().rstrip("\\")
    for rule in (FILE_RULES if is_file else RULES):
        if rule.pattern.search(p):
            return rule
    return None


def _default(path: str, is_file: bool = False) -> tuple[str, str, str]:
    p = path.lower()
    if "\\appdata\\" in p:
        return KEEP, "App data", "Data of an installed app. It goes away when you uninstall the app."
    if is_file:
        return REVIEW, "File", "A large file. Check whether you still need it."
    return REVIEW, "Folder", "Your files. Check before deleting."


# ----------------------------------------------------------------------------------------------- scan
@dataclass
class Scan:
    drives: list = field(default_factory=list)          # [{letter, total, used, free}]
    dirs: dict = field(default_factory=dict)            # path -> bytes, for folders >= RECORD_MIN
    children: dict = field(default_factory=dict)        # path -> [child paths recorded]
    mtimes: dict = field(default_factory=dict)          # path -> newest modification time inside (dev folders)
    dev: list = field(default_factory=list)             # [(path, bytes, newest mtime)]
    files: list = field(default_factory=list)           # [(bytes, path, mtime)] large files
    seconds: float = 0.0
    errors: int = 0


def fixed_drives() -> list[str]:
    """Letters of the local fixed drives (not network, CD or USB)."""
    letters = []
    try:
        import ctypes
        get_type = ctypes.windll.kernel32.GetDriveTypeW
        for letter in string.ascii_uppercase:
            root = f"{letter}:\\"
            if os.path.exists(root) and get_type(root) == 3:            # DRIVE_FIXED
                letters.append(letter)
    except Exception:  # noqa: BLE001 - not Windows
        pass
    return letters


def _walk(path: str, depth: int, scan: Scan, inside_dev: bool) -> tuple[int, float]:
    """Total bytes under ``path`` and the newest mtime in it. Records big folders, dev folders and large files."""
    total, newest = 0, 0.0
    try:
        it = os.scandir(path)
    except OSError:
        scan.errors += 1
        return 0, 0.0
    with it:
        for entry in it:
            try:
                st = entry.stat(follow_symlinks=False)
            except OSError:
                scan.errors += 1
                continue
            if getattr(st, "st_file_attributes", 0) & _REPARSE:
                continue
            if entry.is_dir(follow_symlinks=False):
                name = entry.name.lower()
                is_dev = not inside_dev and name in _DEV_DIRS
                size, mt = _walk(entry.path, depth + 1, scan, inside_dev or is_dev)
                total += size
                newest = max(newest, mt)                      # files only: folder times change on any create
                if size >= RECORD_MIN and not inside_dev:
                    scan.dirs[entry.path] = size
                    scan.children.setdefault(path, []).append(entry.path)
                if is_dev and size >= RECORD_MIN:
                    scan.dev.append((entry.path, size, mt))
            else:
                total += st.st_size
                newest = max(newest, st.st_mtime)
                if st.st_size >= LARGE_FILE_MIN:
                    item = (st.st_size, entry.path, st.st_mtime)
                    if len(scan.files) < 60:
                        heapq.heappush(scan.files, item)
                    else:
                        heapq.heappushpop(scan.files, item)
    return total, newest


def scan_drives(letters=None, roots=None) -> Scan:
    """Scan the given drive letters (default: every fixed drive). ``roots`` scans plain folders instead (tests)."""
    t0 = time.time()
    scan = Scan()
    targets = list(roots) if roots else [f"{x.upper()}:\\" for x in (letters or fixed_drives())]
    for root in targets:
        try:
            du = shutil.disk_usage(root)
            scan.drives.append({"letter": root.rstrip("\\"), "root": root, "total": du.total, "used": du.used, "free": du.free})
        except OSError:
            continue
        size, _ = _walk(root, 0, scan, False)
        scan.dirs[root] = size
    scan.files.sort(reverse=True)
    scan.seconds = time.time() - t0
    return scan


# ----------------------------------------------------------------------------------------------- analysis
@dataclass
class Row:
    path: str
    size: int
    verdict: str
    category: str
    note: str
    drive: str = ""
    kind: str = "folder"
    age_days: int | None = None


def _drive_of(path: str) -> str:
    return path[:2].upper() if len(path) > 1 and path[1] == ":" else ""


def _row(path: str, size: int, is_file: bool = False) -> Row:
    rule = classify(path, is_file)
    if rule:
        v, c, n = rule.verdict, rule.category, rule.note
    else:
        v, c, n = _default(path, is_file)
    return Row(path, size, v, c, n, _drive_of(path), "file" if is_file else "folder")


def _dev_row(path: str, size: int, newest: float, now: float) -> Row:
    age = max(0, int((now - newest) / 86400)) if newest else None
    name = os.path.basename(path).lower()
    row = _row(path, size)
    row.kind, row.age_days = "project", age
    if name in _REINSTALLABLE and row.category == "Project libraries":       # not an app's or global npm's own
        if age is not None and age >= INACTIVE_DAYS:
            row.verdict = SAFE
            row.note = f"Not touched for {age} days. Reinstallable with npm install / pip install -r requirements.txt."
        else:
            row.note = "In recent use. Reinstallable, but delete only if you are done with this project."
    return row


def breakdown(scan: Scan) -> list[Row]:
    """Non-overlapping rows that cover where the space goes, biggest first."""
    rows: list[Row] = []
    now = time.time()
    dev = {p: (s, m) for p, s, m in scan.dev}
    files_by_parent: dict = {}
    for size, path, _ in scan.files:
        files_by_parent.setdefault(os.path.dirname(path), []).append((path, size))

    def expand(path: str, size: int, depth: int):
        rule = classify(path)
        kids = [k for k in scan.children.get(path, []) if scan.dirs.get(k, 0) >= ROW_MIN]
        big_files = [(p, s) for p, s in files_by_parent.get(path, []) if s >= ROW_MIN]
        stop = (rule is not None and rule.stop) or os.path.basename(path).lower() in _DEV_DIRS
        if depth >= MAX_DEPTH or stop or size < EXPAND_MIN or not (kids or big_files):
            if size >= ROW_MIN:
                rows.append(_dev_row(path, size, dev[path][1], now) if path in dev else _row(path, size))
            return
        covered = 0
        for k in sorted(kids, key=lambda k: -scan.dirs[k]):
            expand(k, scan.dirs[k], depth + 1)
            covered += scan.dirs[k]
        for p, s in big_files:
            rows.append(_row(p, s, is_file=True))
            covered += s
        rest = size - covered
        if rest >= ROW_MIN:
            r = _row(path, rest)
            r.path, r.kind = f"{path.rstrip(chr(92))}\\ (other smaller items)", "rest"
            rows.append(r)

    for d in scan.drives:
        expand(d["root"], scan.dirs.get(d["root"], 0), 0)
    rows.sort(key=lambda r: -r.size)
    return rows


def _nested(path: str, parents: list[str]) -> bool:
    p = path.lower().rstrip("\\") + "\\"
    return any(p.startswith(q.lower().rstrip("\\") + "\\") and p != q.lower().rstrip("\\") + "\\" for q in parents)


def quick_wins(scan: Scan, now: float | None = None) -> list[Row]:
    """Everything rated safe to delete, without counting a folder twice when one sits inside another."""
    now = now or time.time()
    found: list[Row] = []
    for path, size in scan.dirs.items():
        rule = classify(path)
        if rule and rule.verdict == SAFE and size >= RECORD_MIN and os.path.basename(path).lower() not in _DEV_DIRS:
            found.append(_row(path, size))
    for path, size, newest in scan.dev:
        r = _dev_row(path, size, newest, now)
        if r.verdict == SAFE:
            found.append(r)
    for size, path, _ in scan.files:
        r = _row(path, size, is_file=True)
        if r.verdict == SAFE:
            found.append(r)
    found.sort(key=lambda r: len(r.path))
    kept: list[Row] = []
    for r in found:
        if not _nested(r.path, [k.path for k in kept]):
            kept.append(r)
    kept.sort(key=lambda r: -r.size)
    return kept


def project_rows(scan: Scan, now: float | None = None) -> list[Row]:
    now = now or time.time()
    rows = [_dev_row(p, s, m, now) for p, s, m in scan.dev]
    rows.sort(key=lambda r: -r.size)
    return rows


def large_file_rows(scan: Scan) -> list[Row]:
    return [_row(p, s, is_file=True) for s, p, _ in scan.files]


_KEEP_APP = re.compile(r"visual c\+\+|redistributable|\.net|runtime|driver|nvidia|intel|realtek|amd |amd\b|^microsoft edge$|^photos$|"
                       r"windows sdk|microsoft edge webview|update health|windows subsystem|wsl", re.I)


def installed_apps() -> list[dict]:
    """Apps from the Windows uninstall list with their estimated size; [] off Windows."""
    try:
        import winreg
    except ImportError:
        return []
    keys = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
    seen, apps = set(), []
    for hive, sub in keys:
        try:
            root = winreg.OpenKey(hive, sub)
        except OSError:
            continue
        with root:
            for i in range(winreg.QueryInfoKey(root)[0]):
                try:
                    with winreg.OpenKey(root, winreg.EnumKey(root, i)) as k:
                        def val(name, _k=k):
                            try:
                                return winreg.QueryValueEx(_k, name)[0]
                            except OSError:
                                return None
                        name = val("DisplayName")
                        if not name or val("SystemComponent") == 1 or val("ParentKeyName"):
                            continue
                        key = name.strip().lower()
                        if key in seen:
                            continue
                        seen.add(key)
                        size_kb = val("EstimatedSize") or 0
                        date = str(val("InstallDate") or "")
                        apps.append({
                            "name": name.strip(), "publisher": (val("Publisher") or "").strip(),
                            "size": int(size_kb) * 1024 if isinstance(size_kb, int) else 0,
                            "installed": f"{date[:4]}-{date[4:6]}-{date[6:8]}" if len(date) == 8 and date.isdigit() else "",
                            "location": (val("InstallLocation") or "").strip(),
                            "verdict": KEEP if _KEEP_APP.search(name) else REVIEW,
                            "note": ("Runtime or driver that other apps need." if _KEEP_APP.search(name)
                                     else "Uninstall in Settings > Apps if you no longer use it."),
                        })
                except OSError:
                    continue
    apps.sort(key=lambda a: -a["size"])
    return apps


# ----------------------------------------------------------------------------------------------- report
def fmt(n: int) -> str:
    if n >= GB:
        return f"{n / GB:.1f} GB"
    if n >= MB:
        return f"{n / MB:.0f} MB"
    return f"{n / 1024:.0f} KB"


_CSS = """
:root{--bg:#0b0f17;--panel:#121826;--line:#232c3d;--text:#e6ebf5;--muted:#8a96ad;--safe:#22c55e;--review:#f59e0b;--keep:#64748b;--accent:#38bdf8}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);font:14px/1.45 "Segoe UI",system-ui,sans-serif}
main{max-width:1280px;margin:0 auto;padding:28px 24px 60px}h1{font-size:26px;margin:0 0 4px}h2{font-size:18px;margin:34px 0 10px}
.sub{color:var(--muted);margin:0 0 22px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:12px;padding:16px}.card .big{font-size:24px;font-weight:600}
.card .muted{color:var(--muted)}.meter{height:10px;border-radius:6px;background:#1d2535;overflow:hidden;margin:10px 0 6px}
.meter i{display:block;height:100%;background:linear-gradient(90deg,var(--accent),#818cf8)}.meter i.hot{background:linear-gradient(90deg,#f97316,#ef4444)}
.win{border-color:#1f5f3a}.win .big{color:var(--safe)}
table{width:100%;border-collapse:collapse;background:var(--panel);border:1px solid var(--line);border-radius:12px;overflow:hidden}
th,td{padding:8px 10px;text-align:left;border-bottom:1px solid var(--line);vertical-align:top}th{background:#161e2e;color:var(--muted);font-weight:600;cursor:pointer;user-select:none;white-space:nowrap}
th:hover{color:var(--text)}tr:last-child td{border-bottom:0}td.num{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
td.path{font-family:Consolas,monospace;font-size:12.5px;word-break:break-all}td.note{color:#c3cbda;font-size:13px}
.bar{height:4px;background:var(--accent);border-radius:2px;margin-top:4px;opacity:.7}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap}
.pill.safe{background:#123d25;color:#4ade80}.pill.review{background:#43300a;color:#fbbf24}.pill.keep{background:#1f2937;color:#9ca3af}
.filters{display:flex;gap:8px;margin:0 0 10px;flex-wrap:wrap}.filters button{background:var(--panel);color:var(--text);border:1px solid var(--line);
border-radius:999px;padding:5px 12px;cursor:pointer}.filters button.on{border-color:var(--accent);color:var(--accent)}
.legend{color:var(--muted);font-size:13px;margin-top:6px}footer{color:var(--muted);margin-top:30px;font-size:12px}
"""

_JS = """
document.querySelectorAll('table.sortable').forEach(t=>{t.querySelectorAll('th').forEach((th,i)=>{th.addEventListener('click',()=>{
const b=t.tBodies[0],rows=[...b.rows],asc=th.dataset.asc!=='1';th.dataset.asc=asc?'1':'0';
rows.sort((x,y)=>{const a=x.cells[i].dataset.v??x.cells[i].innerText,c=y.cells[i].dataset.v??y.cells[i].innerText;
const na=parseFloat(a),nc=parseFloat(c);const r=(!isNaN(na)&&!isNaN(nc))?na-nc:a.localeCompare(c);return asc?r:-r});
rows.forEach(r=>b.appendChild(r))})})});
document.querySelectorAll('.filters').forEach(f=>{const t=document.getElementById(f.dataset.for);f.querySelectorAll('button').forEach(btn=>{
btn.addEventListener('click',()=>{f.querySelectorAll('button').forEach(x=>x.classList.remove('on'));btn.classList.add('on');
const v=btn.dataset.v;[...t.tBodies[0].rows].forEach(r=>{r.style.display=(v==='all'||r.dataset.verdict===v)?'':'none'})})})});
"""


def _e(s) -> str:
    return html.escape(str(s), quote=True)


def _pill(verdict: str) -> str:
    return f'<span class="pill {verdict}">{VERDICT_LABEL[verdict]}</span>'


def _table(tid: str, rows: list[Row], with_age: bool = False, filters: bool = True) -> str:
    if not rows:
        return '<p class="sub">Nothing to show.</p>'
    top = max(r.size for r in rows) or 1
    head = "<th>Drive</th><th>Location</th><th>Type</th><th>Size</th>" + ("<th>Last used</th>" if with_age else "") + \
           "<th>Verdict</th><th>Why / how to clean</th>"
    body = []
    for r in rows:
        age = ""
        if with_age:
            age = f'<td class="num" data-v="{r.age_days if r.age_days is not None else -1}">' + \
                  (f"{r.age_days} days ago" if r.age_days is not None else "-") + "</td>"
        body.append(
            f'<tr data-verdict="{r.verdict}"><td>{_e(r.drive)}</td><td class="path">{_e(r.path)}'
            f'<div class="bar" style="width:{max(2, round(100 * r.size / top))}%"></div></td><td>{_e(r.category)}</td>'
            f'<td class="num" data-v="{r.size}">{fmt(r.size)}</td>{age}'
            f'<td data-v="{r.verdict}">{_pill(r.verdict)}</td><td class="note">{_e(r.note)}</td></tr>')
    flt = ""
    if filters:
        counts = {v: sum(1 for r in rows if r.verdict == v) for v in (SAFE, REVIEW, KEEP)}
        flt = (f'<div class="filters" data-for="{tid}"><button class="on" data-v="all">All ({len(rows)})</button>' +
               "".join(f'<button data-v="{v}">{VERDICT_LABEL[v]} ({counts[v]})</button>' for v in (SAFE, REVIEW, KEEP)) +
               "</div>")
    return f'{flt}<table class="sortable" id="{tid}"><thead><tr>{head}</tr></thead><tbody>{"".join(body)}</tbody></table>'


def _apps_table(apps: list[dict]) -> str:
    if not apps:
        return '<p class="sub">Could not read the installed apps list.</p>'
    body = []
    for a in apps:
        body.append(
            f'<tr data-verdict="{a["verdict"]}"><td>{_e(a["name"])}</td><td>{_e(a["publisher"])}</td>'
            f'<td class="num" data-v="{a["size"]}">{fmt(a["size"]) if a["size"] else "-"}</td>'
            f'<td>{_e(a["installed"] or "-")}</td><td data-v="{a["verdict"]}">{_pill(a["verdict"])}</td>'
            f'<td class="note">{_e(a["note"])}</td></tr>')
    counts = {v: sum(1 for a in apps if a["verdict"] == v) for v in (REVIEW, KEEP)}
    flt = (f'<div class="filters" data-for="apps"><button class="on" data-v="all">All ({len(apps)})</button>'
           f'<button data-v="review">Review ({counts[REVIEW]})</button><button data-v="keep">Keep ({counts[KEEP]})</button></div>')
    return (f'{flt}<table class="sortable" id="apps"><thead><tr><th>App</th><th>Publisher</th><th>Size</th><th>Installed</th>'
            f'<th>Verdict</th><th>Note</th></tr></thead><tbody>{"".join(body)}</tbody></table>'
            '<p class="legend">Sizes are what each installer reports to Windows; some apps report none.</p>')


def build_report(scan: Scan, apps: list[dict] | None = None, now: float | None = None) -> tuple[str, dict]:
    """(html, summary) for a finished scan."""
    now = now or time.time()
    wins = quick_wins(scan, now)
    rows = breakdown(scan)
    projects = project_rows(scan, now)
    bigfiles = large_file_rows(scan)
    apps = apps if apps is not None else []
    safe_total = sum(r.size for r in wins)
    safe_by_drive: dict = {}
    for r in wins:
        safe_by_drive[r.drive] = safe_by_drive.get(r.drive, 0) + r.size

    cards = []
    for d in scan.drives:
        pct = 100 * d["used"] / d["total"] if d["total"] else 0
        cards.append(
            f'<div class="card"><div class="muted">Drive {_e(d["letter"])}</div><div class="big">{fmt(d["free"])} free</div>'
            f'<div class="meter"><i class="{"hot" if pct >= 90 else ""}" style="width:{pct:.0f}%"></i></div>'
            f'<div class="muted">{fmt(d["used"])} used of {fmt(d["total"])} ({pct:.0f}%)<br>'
            f'Safe to delete: {fmt(safe_by_drive.get(d["letter"].upper(), 0))}</div></div>')
    cards.append(f'<div class="card win"><div class="muted">Safe to delete now</div><div class="big">{fmt(safe_total)}</div>'
                 f'<div class="muted">{len(wins)} items, listed under Quick wins</div></div>')

    stamp = time.strftime("%d %b %Y, %H:%M", time.localtime(now))
    doc = f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Storage status - {_e(stamp)}</title><style>{_CSS}</style></head><body><main>
<h1>Storage status</h1>
<p class="sub">Scanned {_e(", ".join(d["letter"] for d in scan.drives))} on {_e(stamp)} in {scan.seconds:.0f} s.
Nothing was deleted: this report only says what is safe and how to clean it. Click a column to sort.</p>
<div class="cards">{"".join(cards)}</div>

<h2>Quick wins: safe to delete</h2>
<p class="sub">Caches, temp files and build output that rebuild or download again by themselves, plus project libraries
untouched for {INACTIVE_DAYS}+ days. Folders inside another listed folder are not counted twice.</p>
{_table("wins", wins, filters=False)}

<h2>Full breakdown: where the space goes</h2>
<p class="sub">Every folder or file of {fmt(ROW_MIN)} or more, opened up so rows do not overlap.
<b>Safe to delete</b>: rebuilds or re-downloads. <b>Review</b>: your call. <b>Keep</b>: system or installed apps.</p>
{_table("all", rows)}

<h2>Project folders (libraries and build output)</h2>
{_table("proj", projects, with_age=True)}

<h2>Large files ({fmt(LARGE_FILE_MIN)}+)</h2>
{_table("files", bigfiles)}

<h2>Installed apps</h2>
{_apps_table(apps)}

<footer>Generated by Flexie. {scan.errors} folders could not be read (usually system folders that need admin).</footer>
</main><script>{_JS}</script></body></html>"""
    summary = {"drives": scan.drives, "safe_total": safe_total, "safe_by_drive": safe_by_drive,
               "wins": wins, "rows": rows, "projects": projects, "files": bigfiles, "apps": apps}
    return doc, summary


def reports_dir() -> str:
    d = os.environ.get("FLEXIE_REPORTS_DIR") or os.path.join(os.path.expanduser("~"), "Documents", "Flexie Reports")
    os.makedirs(d, exist_ok=True)
    return d


def write_report(doc: str, now: float | None = None) -> str:
    path = os.path.join(reports_dir(), time.strftime("storage_status_%Y%m%d_%H%M%S.html", time.localtime(now or time.time())))
    with open(path, "w", encoding="utf-8") as f:
        f.write(doc)
    return path


def spoken_summary(summary: dict, opened: bool) -> str:
    parts = []
    for d in summary["drives"]:
        parts.append(f"{d['letter'][0]} drive has {fmt(d['free'])} free of {fmt(d['total'])}.")
    if summary["safe_total"]:
        top = summary["wins"][0]
        parts.append(f"About {fmt(summary['safe_total'])} is safe to delete; the biggest is {top.category.lower()} "
                     f"at {fmt(top.size)}.")
    else:
        parts.append("I found nothing that is clearly safe to delete.")
    parts.append("I opened the full report in your browser." if opened else "The full report is saved in Documents, Flexie Reports.")
    return " ".join(parts)


# ----------------------------------------------------------------------------------------------- intent
_DRIVE = re.compile(r"\b([a-z])\s*(?::|drive\b)", re.I)


def _requested_drives(command: str) -> list[str]:
    available = set(fixed_drives())
    asked = [m.group(1).upper() for m in _DRIVE.finditer(command or "")]
    return [x for x in asked if x in available]


def handle(orch, command: str) -> bool:
    letters = _requested_drives(command) or None
    orch.speak("Checking your drives. This can take a minute or two.")
    scan = scan_drives(letters)
    if not scan.drives:
        orch.speak("I couldn't read any drives.")
        return True
    doc, summary = build_report(scan, installed_apps())
    path = write_report(doc)
    opened = False
    if os.environ.get("FLEXIE_STORAGE_AUTO_OPEN", "1") != "0":
        try:
            import webbrowser
            from pathlib import Path
            opened = bool(webbrowser.open(Path(path).resolve().as_uri()))
        except Exception as e:  # noqa: BLE001
            logger.info("storage: could not open the report: %s", e)
    orch.speak(spoken_summary(summary, opened))
    return True


PATTERNS = [
    (r"^(?:show |give me |check |get |run )?(?:me )?(?:the |my |a )?(?:storage|disk|drive|disc)s? (?:status|report|usage|analysis|check|health|breakdown)"
     r"(?: report)?(?: (?:of|for|on) (?:the |my )?(?:[a-z]:?|[a-z] drive|all drives))?\??$", 0.97),
    (r"^(?:what(?:'s| is) )?(?:using|taking up|eating|filling) (?:up )?(?:all )?(?:my |the )?(?:storage|disk space|space|disk|drive)\??$", 0.95),
    (r"^(?:what(?:'s| is) )?(?:using|taking up|eating|filling) (?:up )?(?:all )?(?:my |the )?(?:storage|disk space|space)"
     r" (?:on|in) (?:the |my )?(?:[a-z]:?|[a-z] drive)\??$", 0.95),
    (r"^how much (?:storage|disk space|space) (?:do i have|is) (?:left|free|available)\??$", 0.93),
    (r"^(?:my )?(?:storage|disk|drive) is (?:full|almost full|filling up)\??$", 0.93),
    (r"^(?:analy[sz]e|scan) (?:my )?(?:storage|disk space|disks|drives)\??$", 0.95),
]

register("storage_status", handle, patterns=PATTERNS,
         summary="scan the drives and open an HTML report of what uses the space, rated safe to delete / review / keep "
                 "(caches, temp, project libraries, large files, installed apps); deletes nothing",
         effect="read", online=False, example="storage status")
