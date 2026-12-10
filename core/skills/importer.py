"""Import an agentskills.io-style skill (a folder with SKILL.md) into Flexie's skills folder.

    python -m core.skills.importer <folder | SKILL.md | skill.zip | https://git-url> [--name NAME] [--subdir PATH] [--yes]
    python -m core.skills.importer --list
    python -m core.skills.importer --remove NAME

Fetches a skill from a source, checks it, installs it into the skills directory and records where it came from.

Rules:
* a git source must be an explicit ``https://`` URL (no ssh, no file://, no local-network hosts); the clone is shallow
  (``--depth 1``), never prompts for credentials, does not create symlinks, and is killed after ``GIT_TIMEOUT`` s;
* a zip is extracted safely (no absolute paths, no ``..``, no symlinks, size and entry caps);
* every skill is scanned first (core/skills/scanner.py) and the report is shown; a blocked skill is never installed;
* installing needs an explicit yes (CLI y/N prompt; the voice intent asks "confirm skill install");
* an imported skill gets a ``.flexie_import.json`` marker (source, time, scan verdict). Only imported skills can be
  removed, and "removing" moves the folder to ``skills/.removed/`` (dot folders are never loaded), so it can be undone.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from core.skills.loader import default_skills_root, discover_skills
from core.skills.scanner import ScanReport, scan_skill

logger = logging.getLogger("Flexie.Skills.Import")

GIT_TIMEOUT = 60
MARKER = ".flexie_import.json"
ZIP_MAX_ENTRIES = 500
ZIP_MAX_BYTES = 10 * 1024 * 1024
_NAME_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class ImportErrorMsg(Exception):
    """A user-facing reason the import cannot go on."""


@dataclass
class Prepared:
    skill_dir: Path
    source: str
    workdir: Path | None          # temp folder to clean up (None for a local folder)
    report: ScanReport

    def cleanup(self) -> None:
        if self.workdir is not None:
            shutil.rmtree(self.workdir, ignore_errors=True)


# ------------------------------------------------------------------ fetching
def is_git_url(src: str) -> bool:
    return bool(re.match(r"^[a-z][a-z0-9+.\-]*://", src or "", re.I)) or (src or "").startswith("git@")


def git_clone(url: str, dest: Path, timeout: float = GIT_TIMEOUT, runner=subprocess.run) -> Path:
    if not url.lower().startswith("https://"):
        raise ImportErrorMsg("only explicit https:// git URLs are allowed (no ssh, git@, http or file URLs)")
    from core.security.ssrf import is_safe_url
    ok, why = is_safe_url(url)
    if not ok:
        raise ImportErrorMsg(f"refusing that URL: {why}")
    if shutil.which("git") is None and runner is subprocess.run:
        raise ImportErrorMsg("git is not installed")
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1", "GCM_INTERACTIVE": "never"}
    cmd = ["git", "-c", "core.symlinks=false", "-c", "protocol.file.allow=never", "-c", f"core.hooksPath={os.devnull}",
           "clone", "--depth", "1", "--single-branch", "--no-tags", "--", url, str(dest)]
    try:
        res = runner(cmd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        raise ImportErrorMsg(f"git clone took longer than {timeout:.0f} s and was stopped") from None
    except OSError as e:
        raise ImportErrorMsg(f"could not run git: {e}") from None
    if getattr(res, "returncode", 1) != 0:
        raise ImportErrorMsg(f"git clone failed: {(getattr(res, 'stderr', '') or '').strip()[:200]}")
    return dest


def safe_extract_zip(zpath: Path, dest: Path) -> Path:
    try:
        zf = zipfile.ZipFile(zpath)
    except (OSError, zipfile.BadZipFile) as e:
        raise ImportErrorMsg(f"not a valid zip file: {e}") from None
    with zf:
        infos = zf.infolist()
        if len(infos) > ZIP_MAX_ENTRIES:
            raise ImportErrorMsg(f"zip has too many entries ({len(infos)} > {ZIP_MAX_ENTRIES})")
        if sum(i.file_size for i in infos) > ZIP_MAX_BYTES:
            raise ImportErrorMsg("zip is too large when unpacked")
        root = dest.resolve()
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.startswith("/") or re.match(r"^[a-zA-Z]:", name) or ".." in name.split("/"):
                raise ImportErrorMsg(f"zip entry with an unsafe path: {info.filename!r}")
            if (info.external_attr >> 16) & 0o170000 == 0o120000:
                raise ImportErrorMsg(f"zip contains a symlink: {info.filename!r}")
            target = (dest / name).resolve()
            if root not in target.parents and target != root:
                raise ImportErrorMsg(f"zip entry escapes the folder: {info.filename!r}")
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
    return dest


def find_skill_dirs(root: Path, max_depth: int = 4) -> list[Path]:
    root = Path(root)
    if (root / "SKILL.md").is_file():
        return [root]
    found = []
    for p in sorted(root.rglob("SKILL.md")):
        rel = p.relative_to(root)
        if len(rel.parts) - 1 <= max_depth and not any(part.startswith(".") for part in rel.parts):
            found.append(p.parent)
    return found


def prepare(source: str, name: str | None = None, subdir: str | None = None, runner=subprocess.run) -> Prepared:
    """Fetch ``source`` into a temp folder when needed, pick the skill and scan it. Raises ImportErrorMsg."""
    src = (source or "").strip().strip('"')
    if not src:
        raise ImportErrorMsg("no source given")
    workdir = None
    try:
        if is_git_url(src):
            workdir = Path(tempfile.mkdtemp(prefix="flexie-skill-"))
            root = git_clone(src, workdir / "repo", runner=runner)
        else:
            p = Path(os.path.expanduser(src))
            if p.is_file() and p.suffix.lower() == ".zip":
                workdir = Path(tempfile.mkdtemp(prefix="flexie-skill-"))
                root = safe_extract_zip(p, workdir / "unzipped")
            elif p.is_file() and p.name.upper() == "SKILL.MD":
                root = p.parent
            elif p.is_dir():
                root = p
            else:
                raise ImportErrorMsg(f"no such folder, zip or SKILL.md: {src}")
        if subdir:
            root = (root / subdir).resolve()
            if not root.is_dir():
                raise ImportErrorMsg(f"no folder {subdir!r} in the source")
        dirs = find_skill_dirs(root)
        if name:
            dirs = [d for d in dirs if d.name == name] or ([] if len(dirs) > 1 else dirs)
        if not dirs:
            raise ImportErrorMsg("no SKILL.md found in the source")
        if len(dirs) > 1:
            raise ImportErrorMsg("the source holds several skills; pick one with --name: "
                                 + ", ".join(d.name for d in dirs[:12]))
        return Prepared(dirs[0], src, workdir, scan_skill(dirs[0]))
    except BaseException:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
        raise


# ------------------------------------------------------------------ install / list / remove
def install(prep: Prepared, dest_root: Path | None = None, replace: bool = False) -> Path:
    if prep.report.blocked:
        raise ImportErrorMsg("the security scan refused this skill")
    dest_root = Path(dest_root or default_skills_root())
    name = prep.report.name or prep.skill_dir.name
    if not _NAME_RE.match(name):
        raise ImportErrorMsg(f"invalid skill name {name!r}")
    target = dest_root / name
    if target.exists():
        if not replace:
            raise ImportErrorMsg(f"a skill named {name!r} is already installed (remove it first, or use --replace)")
        _move_aside(target, dest_root)
    dest_root.mkdir(parents=True, exist_ok=True)
    shutil.copytree(prep.skill_dir, target, ignore=shutil.ignore_patterns(".git", MARKER), symlinks=False)
    (target / MARKER).write_text(json.dumps({
        "source": prep.source, "installed_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "scan": {"files": prep.report.files, "bytes": prep.report.total_bytes,
                 "warnings": [f.what for f in prep.report.findings if f.level == "warn"]},
    }, indent=2), encoding="utf-8")
    logger.info("Installed skill %s from %s", name, prep.source)
    return target


def _move_aside(path: Path, root: Path) -> Path:
    trash = root / ".removed"
    trash.mkdir(parents=True, exist_ok=True)
    dest = trash / f"{path.name}-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.move(str(path), str(dest))
    return dest


def list_skills(root: Path | None = None) -> list[dict]:
    root = Path(root or default_skills_root())
    return [{"name": s.name, "description": s.description, "imported": (s.path / MARKER).is_file()}
            for s in discover_skills(root)]


def remove(name: str, root: Path | None = None) -> Path:
    """Move an IMPORTED skill to skills/.removed/. Bundled skills are never removed."""
    root = Path(root or default_skills_root())
    if not _NAME_RE.match(name or ""):
        raise ImportErrorMsg(f"invalid skill name {name!r}")
    target = root / name
    if not target.is_dir():
        raise ImportErrorMsg(f"no installed skill named {name!r}")
    if not (target / MARKER).is_file():
        raise ImportErrorMsg(f"{name!r} came with Flexie, not from an import, so I won't remove it")
    return _move_aside(target, root)


# ------------------------------------------------------------------ CLI
def main(argv: list[str] | None = None, input_fn=input) -> int:
    ap = argparse.ArgumentParser(prog="python -m core.skills.importer", description="Import a SKILL.md skill into Flexie")
    ap.add_argument("source", nargs="?", help="folder, SKILL.md, .zip or https git URL")
    ap.add_argument("--name", help="which skill, when the source holds several")
    ap.add_argument("--subdir", help="folder inside the source that holds the skill")
    ap.add_argument("--dest", help="skills folder (default: Flexie's skills/)")
    ap.add_argument("--yes", action="store_true", help="install without the y/N question (scan still applies)")
    ap.add_argument("--replace", action="store_true", help="replace an installed skill of the same name")
    ap.add_argument("--list", action="store_true", help="list installed skills")
    ap.add_argument("--remove", metavar="NAME", help="remove an imported skill (moved to skills/.removed)")
    args = ap.parse_args(argv)
    dest = Path(args.dest) if args.dest else None
    try:
        if args.list:
            for s in list_skills(dest):
                print(f"{s['name']:<28} {'imported' if s['imported'] else 'bundled ':<9} {s['description']}")
            return 0
        if args.remove:
            print(f"Moved to {remove(args.remove, dest)}")
            return 0
        if not args.source:
            ap.print_help()
            return 2
        prep = prepare(args.source, args.name, args.subdir)
        try:
            print(prep.report.text())
            if prep.report.blocked:
                return 1
            if not args.yes:
                answer = (input_fn(f"Install skill '{prep.report.name}'? [y/N] ") or "").strip().lower()
                if answer not in ("y", "yes"):
                    print("Not installed.")
                    return 1
            print(f"Installed to {install(prep, dest, args.replace)}")
            return 0
        finally:
            prep.cleanup()
    except ImportErrorMsg as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
