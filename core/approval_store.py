"""Remembered approvals: "yes, always" / "no, never" for one specific action.

A small permission memory backed by a JSON file.

A rule is keyed by a NORMALISED ACTION SIGNATURE: the action kind plus the exact (lower-cased, filler-stripped)
command text, e.g. ``"app:open spotify"``. There is no wildcard and no blanket allow: "always allow open spotify" never
covers "open steam".

HARD SAFETY: some kinds of action are always asked about, whatever the user said before. ``always_allow`` is refused for
power (shutdown / restart / sleep / log off), deleting or wiping files or memory, payments and purchases, sending
email or messages, and git push / deploy / publish. ``always_deny`` is accepted for everything.

Storage: ``utils.paths.data_file('flexie_approvals.json')``, written atomically (temp file + ``os.replace`` with a few
retries, since Windows briefly locks files that a virus scanner or indexer is reading). Under pytest
(``PYTEST_CURRENT_TEST``) the default file is never read or written: the store is in-memory unless a path is passed.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import time

logger = logging.getLogger("Flexie.Approvals")

ALWAYS_ALLOW = "always_allow"
ALWAYS_DENY = "always_deny"
DECISIONS = (ALWAYS_ALLOW, ALWAYS_DENY)
DEFAULT_FILE = "flexie_approvals.json"

# Kinds that must ALWAYS ask. Checked against the whole command, before and after normalisation.
_PROTECTED = (
    ("power", re.compile(r"\b(shut\s*down|shutdown|power\s*(?:off|down)|restart|reboot|log\s*off|log\s*out|sign\s*out|"
                         r"sleep|hibernate|lock\s+(?:the\s+)?(?:pc|computer|screen|workstation))\b", re.I)),
    ("delete", re.compile(r"\b(delete|erase|wipe|remove|purge|shred|destroy|nuke|trash|uninstall|overwrite|truncate|"
                          r"format|empty\s+(?:the\s+)?(?:trash|recycle)|clear\s+(?:all|out|(?:your\s+|my\s+)?memory|history)|"
                          r"forget\s+everything|get\s+rid\s+of|drop\s+(?:the\s+)?(?:table|database)|factory\s+reset|reset)\b",
                          re.I)),
    ("payment", re.compile(r"\b(pay|payment|purchase|buy|order|checkout|transfer|send\s+money|wire|donate|withdraw|venmo|"
                           r"paypal|subscribe|book)\b|\$\s*\d", re.I)),
    ("message", re.compile(r"\b(send|email|e-mail|mail|text|message|sms|whatsapp|dm|reply|forward|tweet|post|invite|"
                           r"call)\b", re.I)),
    ("deploy", re.compile(r"\b(git\s+push|push|deploy|publish|release|merge|force[-\s]push)\b", re.I)),
)

# Words dropped from a command before it becomes a key, so "please open spotify" and "open spotify now" match.
_FILLER = frozenset("please flexie flexi hey hi can could would you will just now for me kindly ok okay".split())

# Coarse action kind, used only as a readable prefix of the key (never to widen a rule).
_KINDS = (
    ("app", re.compile(r"^(?:open|launch|start|close|quit|exit)\b")),
    ("media", re.compile(r"^(?:play|pause|resume|skip|next|previous|stop)\b")),
    ("system", re.compile(r"\b(?:volume|brightness|mute|unmute|wifi|bluetooth|mode)\b")),
    ("file", re.compile(r"\b(?:file|folder|document|rename|move|copy)\b")),
    ("browser", re.compile(r"\b(?:click|type|fill|tab|page|website|navigate|go\s+to)\b")),
)

# Replies to a confirmation question that also ask to remember the answer. Whole-reply matches only.
#   allow: "yes, always" | "yes always" | "always allow this" | "allow this always" | "always do that" |
#          "yes, and don't ask again" | "yes, remember that"
#   deny:  "no, never" | "never allow this" | "never do that" | "always deny this" | "no, and never ask again"
# A bare "always" / "never" is deliberately NOT accepted: it has to come in one of these combined forms.
_YES = r"(?:yes|yeah|yep|yup|sure|ok|okay|confirm|go\s+ahead|do\s+it)"
_NO = r"(?:no|nope|nah|cancel)"
_THIS = r"(?:this|that|it)"
_END = r"(?:\s+from\s+now\s+on)?[\s,.!]*(?:please|thanks)?[\s.!]*$"
_ALLOW_REPLY = re.compile(
    r"^(?:"
    rf"{_YES}[\s,.!]+(?:and\s+)?always(?:\s+allow(?:\s+{_THIS})?|\s+do\s+{_THIS}|\s+yes)?"
    rf"|(?:{_YES}[\s,.!]+(?:and\s+)?)?(?:always\s+allow(?:\s+{_THIS})?|allow\s+(?:{_THIS}\s+)?always|always\s+do\s+{_THIS})"
    rf"|{_YES}[\s,.!]+(?:and\s+)?(?:remember\s+{_THIS}|don'?t\s+ask\s+(?:me\s+)?again|do\s+not\s+ask\s+(?:me\s+)?again)"
    rf"){_END}", re.I)
_DENY_REPLY = re.compile(
    r"^(?:"
    rf"{_NO}[\s,.!]+(?:and\s+)?never(?:\s+allow(?:\s+{_THIS})?|\s+do\s+{_THIS}|\s+ask\s+(?:me\s+)?again)?"
    rf"|(?:{_NO}[\s,.!]+(?:and\s+)?)?(?:never\s+allow(?:\s+{_THIS})?|never\s+do\s+{_THIS}|always\s+(?:deny|block|refuse)"
    rf"(?:\s+{_THIS})?|don'?t\s+ever\s+(?:do|allow)\s+{_THIS})"
    r")(?:\s+again)?" + _END, re.I)


def _norm_words(command: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9$%@.+:/\\_-]+", (command or "").lower().replace("’", "'"))
            if w not in _FILLER and w.strip(".")]


def normalize_command(command: str) -> str:
    return " ".join(w.strip(".") for w in _norm_words(command)).strip()


def action_kind(command: str) -> str:
    text = normalize_command(command)
    for kind, pat in _KINDS:
        if pat.search(text):
            return kind
    return "cmd"


def action_signature(command: str) -> str:
    """Narrow, exact key for one action: '<kind>:<normalised command>'. Empty string for an empty command."""
    text = normalize_command(command)
    return f"{action_kind(command)}:{text}" if text else ""


def protected_kind(command: str) -> str:
    """The hard-safety category this command falls into ('' if none). Such actions can never be always-allowed."""
    raw = command or ""
    for kind, pat in _PROTECTED:
        if pat.search(raw) or pat.search(normalize_command(raw)):
            return kind
    return ""


def can_always_allow(command: str) -> bool:
    return bool(action_signature(command)) and not protected_kind(command)


def parse_remember_reply(text: str) -> str | None:
    """ALWAYS_ALLOW for "yes, always" / "always allow this"; ALWAYS_DENY for "no, never" / "never allow this"; else None.

    A bare "yes" or "no" is NOT a remember reply: those keep their one-off meaning (danger_gate.is_confirmation).
    """
    t = " ".join((text or "").strip().split())
    if not t or len(t) > 80:
        return None
    if _DENY_REPLY.match(t):
        return ALWAYS_DENY
    if _ALLOW_REPLY.match(t):
        return ALWAYS_ALLOW
    return None


class ApprovalStore:
    """Persistent {signature -> rule}. Thread-safe. Use ``default_store()`` for the app-wide instance."""

    def __init__(self, path: str | None = None):
        if path:
            self.path = path
        elif os.environ.get("PYTEST_CURRENT_TEST"):
            self.path = None                                   # tests never touch the real file
        else:
            from utils.paths import data_file
            self.path = data_file(DEFAULT_FILE)
        self._lock = threading.RLock()
        self._rules: dict[str, dict] = {}
        self._loaded = False

    # ---------------------------------------------------------------- storage
    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if not self.path or not os.path.exists(self.path):
            return
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
            rules = data.get("rules", {}) if isinstance(data, dict) else {}
            for sig, rule in rules.items():
                if isinstance(rule, dict) and rule.get("decision") in DECISIONS and isinstance(sig, str) and sig:
                    self._rules[sig] = rule
        except Exception as e:  # noqa: BLE001 -- a broken file means "no remembered rules", never a crash
            logger.warning("could not read approvals file %s: %s", self.path, e)

    def _save(self) -> bool:
        if not self.path:
            return True
        payload = json.dumps({"version": 1, "rules": self._rules}, indent=2, ensure_ascii=False)
        folder = os.path.dirname(os.path.abspath(self.path))
        for attempt in range(5):
            tmp = None
            try:
                os.makedirs(folder, exist_ok=True)
                fd, tmp = tempfile.mkstemp(prefix=".approvals-", suffix=".tmp", dir=folder)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp, self.path)
                return True
            except OSError as e:
                logger.debug("approvals save attempt %d failed: %s", attempt + 1, e)
                if tmp and os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                time.sleep(0.05 * (attempt + 1))
        logger.warning("could not save approvals file %s", self.path)
        return False

    # ---------------------------------------------------------------- rules
    def set_rule(self, command: str, decision: str) -> tuple[bool, str]:
        """Remember ``decision`` for exactly this action. Returns (ok, reason); refuses unsafe always-allow rules."""
        if decision not in DECISIONS:
            return False, "unknown decision"
        sig = action_signature(command)
        if not sig:
            return False, "empty command"
        if decision == ALWAYS_ALLOW:
            kind = protected_kind(command)
            if kind:
                return False, f"protected:{kind}"
        with self._lock:
            self._load()
            self._rules[sig] = {"decision": decision, "command": " ".join((command or "").split())[:200],
                                "created": time.time()}
            self._save()
        return True, sig

    def lookup(self, command: str) -> str | None:
        """ALWAYS_ALLOW / ALWAYS_DENY for this exact action, or None (ask as usual).

        An always-allow rule on a protected action (e.g. hand-edited into the file) is ignored.
        """
        sig = action_signature(command)
        if not sig:
            return None
        with self._lock:
            self._load()
            rule = self._rules.get(sig)
        decision = rule.get("decision") if rule else None
        if decision == ALWAYS_ALLOW and protected_kind(command):
            return None
        return decision

    def list_rules(self) -> list[dict]:
        with self._lock:
            self._load()
            return [{"signature": sig, **rule} for sig, rule in sorted(self._rules.items(),
                                                                        key=lambda kv: kv[1].get("created", 0))]

    def remove_rule(self, command: str) -> bool:
        sig = action_signature(command)
        with self._lock:
            self._load()
            if sig in self._rules:
                del self._rules[sig]
                self._save()
                return True
        return False

    def clear(self, decision: str | None = None) -> int:
        """Forget all rules (or only the always-allow / always-deny ones). Returns how many were removed."""
        with self._lock:
            self._load()
            doomed = [s for s, r in self._rules.items() if decision is None or r.get("decision") == decision]
            for sig in doomed:
                del self._rules[sig]
            if doomed:
                self._save()
            return len(doomed)

    def summary(self) -> str:
        """One spoken sentence listing the rules (for a future "what have I approved" voice intent)."""
        rules = self.list_rules()
        if not rules:
            return "You have no remembered approvals."
        allow = [r["command"] for r in rules if r["decision"] == ALWAYS_ALLOW]
        deny = [r["command"] for r in rules if r["decision"] == ALWAYS_DENY]
        parts = []
        if allow:
            parts.append("Always allowed: " + "; ".join(allow[:5]) + ("" if len(allow) <= 5 else f" and {len(allow) - 5} more"))
        if deny:
            parts.append("Never allowed: " + "; ".join(deny[:5]) + ("" if len(deny) <= 5 else f" and {len(deny) - 5} more"))
        return ". ".join(parts) + "."


_default: ApprovalStore | None = None
_default_lock = threading.Lock()


def default_store() -> ApprovalStore:
    global _default
    with _default_lock:
        if _default is None or (_default.path is None) != bool(os.environ.get("PYTEST_CURRENT_TEST")):
            _default = ApprovalStore()
        return _default


def list_rules() -> list[dict]:
    return default_store().list_rules()


def clear_rules(decision: str | None = None) -> int:
    return default_store().clear(decision)
