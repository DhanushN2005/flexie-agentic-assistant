"""Append-only, hash-chained audit log of what Flexie did on the user's behalf.

One JSON record per action, secrets stripped before they
are written, in a JSONL file (``data_file('flexie_audit.jsonl')``, or ``FLEXIE_AUDIT_LOG``) and
every line carries ``prev``, the sha256 of the line before it, so editing, deleting or reordering a line breaks the
chain and ``verify_chain()`` says where.

Recorded: approved dangerous actions, sent email, deleted files, power actions, remembered-approval changes,
skill installs and sandboxed runs. A record is ``{"ts", "action", "source", "result", "prev", ...}``; ``source`` is
user / agent / schedule / system. Every string goes through ``core.security.credential_stripper.strip``.

The file rotates at 5 MB: it is renamed to ``flexie_audit.<timestamp>.jsonl`` (never deleted) and the first line
of the new file chains to the last line of the old one.

Limits: the chain shows that a line was changed, removed or inserted, but someone who can write the file can also
rewrite the whole chain from that point, or cut lines off the end. It is tamper-evident against casual or partial
edits, not tamper-proof.
"""
from __future__ import annotations

import glob
import hashlib
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from datetime import datetime

from utils.paths import data_file

logger = logging.getLogger("Flexie.Audit")

AUDIT_NAME = "flexie_audit.jsonl"
MAX_BYTES = 5 * 1024 * 1024
GENESIS = "0" * 64
SOURCES = ("user", "agent", "schedule", "system")
_SOURCE_ALIASES = {"automation": "schedule", "scheduler": "schedule", "macro": "schedule", "retired": "schedule",
                   "voice": "user", "ui": "user", "web": "user", "mobile": "user", "telegram": "user"}
_MAX_FIELD = 500


def audit_path() -> str:
    return os.getenv("FLEXIE_AUDIT_LOG") or data_file(AUDIT_NAME)


def _line_hash(line: bytes) -> str:
    return hashlib.sha256(line.rstrip(b"\r\n")).hexdigest()


def _strip(text: str) -> str:
    try:
        from core.security.credential_stripper import strip
        return strip(text)
    except Exception:  # noqa: BLE001
        return text


def _clean(value, depth: int = 0):
    """Secrets out, size bounded, JSON-safe."""
    if depth > 4:
        return "..."
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        s = _strip(value)
        return s if len(s) <= _MAX_FIELD else s[:_MAX_FIELD] + "..."
    if isinstance(value, dict):
        return {str(k)[:60]: _clean(v, depth + 1) for k, v in list(value.items())[:30]}
    if isinstance(value, (list, tuple, set)):
        return [_clean(v, depth + 1) for v in list(value)[:30]]
    return _clean(str(value), depth + 1)


def normalise_source(source) -> str:
    s = str(source or "user").strip().lower()
    s = _SOURCE_ALIASES.get(s, s)
    return s if s in SOURCES else "system"


_ACTION_RULES = (
    ("power", re.compile(r"\b(?:shut\s*down|shutdown|restart|reboot|hibernate|log\s*off|sign\s*out|power\s*off|"
                         r"turn\s+off\s+(?:the\s+)?(?:pc|computer|laptop|system))\b", re.I)),
    ("email.send", re.compile(r"\b(?:send|reply|forward)\b.*\b(?:e-?mail|mail)\b|\bsend\s+it\b", re.I)),
    ("message.send", re.compile(r"\b(?:send|reply|forward)\b.*\b(?:message|whatsapp|text|sms)\b", re.I)),
    ("file.delete", re.compile(r"\b(?:delete|erase|wipe|remove|shred|empty\s+(?:the\s+)?recycle)\b", re.I)),
    ("skill.install", re.compile(r"\binstall\b.*\bskill\b|\bskill\b.*\binstall\b", re.I)),
)


def classify_action(command: str) -> str:
    """A short action name for an approved command ("power", "email.send", "file.delete", ...)."""
    text = command or ""
    for name, rx in _ACTION_RULES:
        if rx.search(text):
            return name
    return "approved_action"


@dataclass
class ChainCheck:
    ok: bool
    entries: int
    problem: str = ""
    line: int = 0                 # 1-based line where the chain broke (0 when ok)

    def __bool__(self) -> bool:
        return self.ok


class AuditLog:
    def __init__(self, path: str | None = None, max_bytes: int = MAX_BYTES):
        self._path = path
        self.max_bytes = int(max_bytes)
        self._lock = threading.RLock()

    @property
    def path(self) -> str:
        return self._path or audit_path()

    # ---------------------------------------------------------------------------------------------- writing
    @staticmethod
    def _last_line(path: str) -> bytes | None:
        try:
            with open(path, "rb") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                if size == 0:
                    return None
                chunk = 4096
                data = b""
                pos = size
                while pos > 0:
                    step = min(chunk, pos)
                    pos -= step
                    f.seek(pos)
                    data = f.read(step) + data
                    lines = [x for x in data.split(b"\n") if x.strip()]
                    if len(lines) >= 2 or pos == 0:
                        return lines[-1] if lines else None
                    chunk *= 2
        except FileNotFoundError:
            return None
        return None

    def _rotate(self, path: str) -> str:
        stem = path[:-6] if path.endswith(".jsonl") else path
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        n = 0
        target = f"{stem}.{stamp}-{n:03d}.jsonl"           # fixed width: name order == rotation order
        while os.path.exists(target):
            n += 1
            target = f"{stem}.{stamp}-{n:03d}.jsonl"
        os.replace(path, target)
        return target

    def rotated_files(self) -> list[str]:
        path = self.path
        stem = path[:-6] if path.endswith(".jsonl") else path
        return sorted(p for p in glob.glob(glob.escape(stem) + ".*.jsonl") if p != path)

    def record(self, action: str, source: str = "user", result: str = "ok", detail=None, **extra) -> dict | None:
        """Append one record. Never raises (an audit failure must not stop the action); returns the record."""
        try:
            with self._lock:
                path = self.path
                os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
                last = self._last_line(path)
                prev = _line_hash(last) if last else GENESIS
                if last is not None and os.path.getsize(path) >= self.max_bytes:
                    self._rotate(path)
                entry = {"ts": datetime.now().astimezone().isoformat(timespec="seconds"),
                         "action": _clean(str(action or "unknown"))[:80],
                         "source": normalise_source(source),
                         "result": _clean(str(result if result is not None else ""))}
                if detail not in (None, ""):
                    entry["detail"] = _clean(detail)
                for k, v in extra.items():
                    if k not in entry and k != "prev":
                        entry[str(k)[:40]] = _clean(v)
                entry["prev"] = prev
                line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str)
                with open(path, "ab") as f:
                    f.write(line.encode("utf-8") + b"\n")
                    f.flush()
                    try:
                        os.fsync(f.fileno())
                    except OSError:
                        pass
                return entry
        except Exception as e:  # noqa: BLE001
            logger.warning("audit record %s failed: %s", action, e)
            return None

    # ---------------------------------------------------------------------------------------------- reading
    def entries(self, since: datetime | None = None, limit: int | None = None) -> list[dict]:
        out: list[dict] = []
        try:
            with open(self.path, "rb") as f:
                for raw in f:
                    if not raw.strip():
                        continue
                    try:
                        e = json.loads(raw.decode("utf-8"))
                    except Exception:  # noqa: BLE001
                        continue
                    if since is not None:
                        try:
                            ts = datetime.fromisoformat(e.get("ts", ""))
                            if ts.replace(tzinfo=None) < since.replace(tzinfo=None):
                                continue
                        except Exception:  # noqa: BLE001
                            continue
                    out.append(e)
        except FileNotFoundError:
            return []
        return out[-limit:] if limit else out

    def today(self) -> list[dict]:
        start = datetime.combine(datetime.now().date(), datetime.min.time())
        return self.entries(since=start)

    def verify_chain(self) -> ChainCheck:
        """Check every ``prev`` link of the current file (and its link to the latest rotated file)."""
        path = self.path
        try:
            with open(path, "rb") as f:
                lines = [ln for ln in f.read().split(b"\n")]
        except FileNotFoundError:
            return ChainCheck(True, 0, "no audit log yet")
        if lines and lines[-1] == b"":
            lines.pop()
        prev_line: bytes | None = None
        count = 0
        for i, raw in enumerate(lines, start=1):
            if not raw.strip():
                return ChainCheck(False, count, "blank line inside the log", i)
            try:
                e = json.loads(raw.decode("utf-8"))
                link = e["prev"]
            except Exception:  # noqa: BLE001
                return ChainCheck(False, count, "a line is not a valid audit record", i)
            if prev_line is None:
                if link != GENESIS:
                    rotated = self.rotated_files()
                    if not rotated:
                        return ChainCheck(False, count, "the first record continues an older log that is missing", i)
                    last = self._last_line(rotated[-1])
                    if not last or _line_hash(last) != link:
                        return ChainCheck(False, count, "the first record does not match the end of the rotated log", i)
            elif link != _line_hash(prev_line):
                return ChainCheck(False, count, "a record was changed, removed or inserted", i)
            prev_line = raw
            count += 1
        return ChainCheck(True, count)


_DEFAULT = AuditLog()


def default_log() -> AuditLog:
    return _DEFAULT


def record(action: str, source: str = "user", result: str = "ok", detail=None, **extra) -> dict | None:
    return _DEFAULT.record(action, source=source, result=result, detail=detail, **extra)


def entries(since: datetime | None = None, limit: int | None = None) -> list[dict]:
    return _DEFAULT.entries(since=since, limit=limit)


def today() -> list[dict]:
    return _DEFAULT.today()


def verify_chain() -> ChainCheck:
    return _DEFAULT.verify_chain()


__all__ = ["AuditLog", "ChainCheck", "GENESIS", "audit_path", "classify_action", "default_log", "entries",
           "normalise_source", "record", "today", "verify_chain"]
