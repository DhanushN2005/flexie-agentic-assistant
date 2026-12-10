"""Voice intents for skills: "install skill X", "confirm skill install", "list skills", "remove skill X".

Install / list / remove skills with provenance; the fetching, the
security scan and the install itself live in core/skills/importer.py and core/skills/scanner.py.

"install skill X" is registered with effect "irreversible" (the agent must get the user's confirm before it runs),
and the handler itself never installs: it fetches, scans and reads the verdict, then waits for "confirm skill install"
(3 minutes). X can be an https git URL, a folder / zip path, or the name of a folder or zip in Downloads.
"remove skill X" only works on imported skills and moves the folder to skills/.removed/ (undoable).
"""
from __future__ import annotations

import logging
import os
import re
import time
from pathlib import Path

from core import feature_registry

logger = logging.getLogger("Flexie.Features.Skills")

PENDING_TTL = 180.0


def _importer():
    from core.skills import importer
    return importer


def _skills_root():
    from core.skills.loader import default_skills_root
    return default_skills_root()


def resolve_source(x: str, downloads: Path | None = None) -> str:
    """URL / path as given, else a folder or zip of that name in Downloads (spaces read as dashes too)."""
    x = (x or "").strip().strip("\"'").rstrip(".")
    if not x or _importer().is_git_url(x) or os.path.exists(os.path.expanduser(x)):
        return x
    dl = downloads or Path.home() / "Downloads"
    for cand in (x, x.replace(" ", "-"), x.replace(" ", "_"), x.replace(" ", "")):
        for p in (dl / cand, dl / f"{cand}.zip"):
            if p.exists():
                return str(p)
    return x


def _say(orch, text: str) -> None:
    orch.speak(text)


def handle_install(orch, cmd: str) -> bool:
    m = re.search(r"\binstall (?:the |a |new )?skill(?: from)?\s+(.+)$", cmd, re.I)
    if not m:
        _say(orch, "Which skill? Say 'install skill' followed by a git URL, a folder, or a zip in your Downloads.")
        return True
    imp = _importer()
    _clear_pending(orch)
    try:
        prep = imp.prepare(resolve_source(m.group(1)))
    except imp.ImportErrorMsg as e:
        _say(orch, f"I couldn't import that skill: {e}.")
        return True
    logger.info("skill scan report:\n%s", prep.report.text())
    try:
        orch.send_to_ui("SKILL_SCAN", prep.report.text())
    except Exception:  # noqa: BLE001
        pass
    if prep.report.blocked:
        prep.cleanup()
        _say(orch, prep.report.spoken())
        return True
    orch._skill_install_pending = {"prep": prep, "since": time.monotonic()}
    _say(orch, f"{prep.report.spoken()} {prep.report.description} Say 'confirm skill install' to install it, "
               "or 'cancel skill install'.")
    return True


def _clear_pending(orch):
    pending = getattr(orch, "_skill_install_pending", None)
    orch._skill_install_pending = None
    if pending:
        try:
            pending["prep"].cleanup()
        except Exception:  # noqa: BLE001
            pass
    return pending


def handle_confirm(orch, cmd: str) -> bool:
    pending = getattr(orch, "_skill_install_pending", None)
    if not pending or time.monotonic() - pending["since"] > PENDING_TTL:
        _clear_pending(orch)
        _say(orch, "There's no skill waiting to be installed. Say 'install skill' and the source first.")
        return True
    if re.search(r"\b(?:cancel|don'?t|do not|abort)\b", cmd, re.I):
        _clear_pending(orch)
        _say(orch, "Okay, I didn't install it.")
        return True
    imp = _importer()
    prep = pending["prep"]
    try:
        path = imp.install(prep, _skills_root())
        _say(orch, f"Installed skill {prep.report.name}. I'll use it from the next request.")
        logger.info("installed skill at %s", path)
    except imp.ImportErrorMsg as e:
        _say(orch, f"I couldn't install it: {e}.")
    finally:
        _clear_pending(orch)
    return True


def handle_list(orch, cmd: str) -> bool:
    skills = _importer().list_skills(_skills_root())
    if not skills:
        _say(orch, "No skills are installed.")
        return True
    names = ", ".join(s["name"] + (" (imported)" if s["imported"] else "") for s in skills)
    _say(orch, f"I have {len(skills)} skill{'s' if len(skills) != 1 else ''}: {names}.")
    return True


def handle_remove(orch, cmd: str) -> bool:
    m = re.search(r"\b(?:remove|uninstall|delete) (?:the )?skill\s+(.+)$", cmd, re.I)
    if not m:
        _say(orch, "Which skill should I remove?")
        return True
    name = re.sub(r"\s+", "-", m.group(1).strip().strip("\"'.").lower())
    imp = _importer()
    try:
        imp.remove(name, _skills_root())
        _say(orch, f"Removed skill {name}. It's kept in the skills dot-removed folder if you want it back.")
    except imp.ImportErrorMsg as e:
        _say(orch, f"I couldn't remove it: {e}.")
    return True


feature_registry.register(
    "skill_install", handle_install,
    patterns=[(r"^(?:please )?install (?:the |a |new )?skill\b", 0.97)],
    summary="import a SKILL.md skill from an https git URL, folder or zip: security scan first, installs only after "
            "the user says 'confirm skill install'",
    effect="irreversible", online=True, example="install skill https://github.com/user/my-skill")
feature_registry.register(
    "skill_install_confirm", handle_confirm,
    patterns=[(r"^(?:confirm|cancel|abort) (?:the )?skill install(?:ation)?$", 0.98),
              (r"^(?:yes,? )?install (?:that|the) skill$", 0.96)],
    summary="answer the pending skill install: 'confirm skill install' or 'cancel skill install'",
    effect="write", online=False, example="confirm skill install")
feature_registry.register(
    "skill_list", handle_list,
    patterns=[(r"^(?:list|show)(?: me)? (?:my |the |all |installed )*skills$", 0.97),
              (r"^what skills (?:are installed|do you have installed)\??$", 0.95)],
    summary="list the installed skills (bundled and imported)", effect="read", online=False, example="list skills")
feature_registry.register(
    "skill_remove", handle_remove,
    patterns=[(r"^(?:remove|uninstall|delete) (?:the )?skill\b", 0.97)],
    summary="remove an imported skill (moved to skills/.removed, can be restored)",
    effect="write", online=False, example="remove skill pdf-helper")
