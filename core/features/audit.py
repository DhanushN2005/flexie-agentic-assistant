"""Voice access to the audit log (core/security/audit_log.py).

    "what did you do today"          -> audit_today    (a spoken summary of today's recorded actions)
    "show the audit log"             -> audit_show     (the latest records)
    "verify the audit log"           -> audit_verify   (checks the sha256 hash chain)

Reads back and summarises the action log.
"""
from __future__ import annotations

import logging
from collections import Counter

from core.feature_registry import register

logger = logging.getLogger("Flexie.AuditFeature")

SHOW_COUNT = 5

_LABELS = {
    "sandbox.run": "sandboxed run", "email.send": "email sent", "message.send": "message sent",
    "file.delete": "file deletion", "power": "power action", "skill.install": "skill install",
    "approved_action": "approved action", "approval.change": "approval change", "vault.set": "vault key stored",
    "vault.delete": "vault key deleted", "vault.migrate": "keys moved to the vault",
}


def _label(action: str) -> str:
    return _LABELS.get(action, (action or "action").replace(".", " ").replace("_", " "))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def _say(orch, text: str) -> None:
    try:
        orch.speak(text)
    except Exception as e:  # noqa: BLE001
        logger.debug("speak failed: %s", e)


def summarise_today(records: list[dict]) -> str:
    if not records:
        return "I have nothing in the audit log for today."
    counts = Counter(_label(r.get("action", "")) for r in records)
    parts = [f"{n} {name}" + ("" if n == 1 or name.endswith("s") else "s") for name, n in counts.most_common(5)]
    failed = sum(1 for r in records if str(r.get("result", "")).lower() not in ("ok", "executed", "started", ""))
    text = f"Today I recorded {_plural(len(records), 'action')}: " + ", ".join(parts) + "."
    if failed:
        text += f" {failed} of them did not succeed."
    return text


def describe(record: dict) -> str:
    ts = str(record.get("ts", ""))
    clock = ts[11:16] if len(ts) >= 16 else ts
    detail = str(record.get("detail", "") or "")[:60]
    who = record.get("source", "user")
    line = f"{clock} {_label(record.get('action', ''))} by {who}, {record.get('result', '')}"
    return line + (f": {detail}" if detail else "")


def handle_today(orch, command: str) -> bool:
    from core.security import audit_log
    _say(orch, summarise_today(audit_log.today()))
    return True


def handle_show(orch, command: str) -> bool:
    from core.security import audit_log
    recs = audit_log.entries(limit=SHOW_COUNT)
    if not recs:
        _say(orch, "The audit log is empty.")
        return True
    _say(orch, f"The last {_plural(len(recs), 'record')}: " + "; ".join(describe(r) for r in reversed(recs)) + ".")
    return True


def handle_verify(orch, command: str) -> bool:
    from core.security import audit_log
    check = audit_log.verify_chain()
    if check.ok:
        _say(orch, f"The audit log is intact: {_plural(check.entries, 'record')}, hash chain verified."
             if check.entries else "There is no audit log yet, so there is nothing to verify.")
    else:
        _say(orch, f"Warning: the audit log failed verification at line {check.line}: {check.problem}. "
                   f"{_plural(check.entries, 'record')} before it are intact.")
    return True


register(
    "audit_today", handle_today,
    patterns=[(r"\bwhat\s+(?:did|have)\s+you\s+(?:do|done)\s+today\b", 0.95),
              (r"\bwhat\s+(?:actions\s+)?did\s+you\s+(?:take|perform|run)\s+today\b", 0.94)],
    summary="spoken summary of today's audited actions (approved actions, emails, deletions, sandboxed runs)",
    effect="read", online=False, example="what did you do today")

register(
    "audit_show", handle_show,
    patterns=[(r"\b(?:show|read|open|display|list)\s+(?:me\s+)?(?:the\s+|my\s+|your\s+)?audit\s+(?:log|trail)\b", 0.96)],
    summary="read out the latest audit log records", effect="read", online=False, example="show the audit log")

register(
    "audit_verify", handle_verify,
    patterns=[(r"\b(?:verify|check|validate)\s+(?:the\s+|my\s+|your\s+)?audit\s+(?:log|trail|chain)\b", 0.97)],
    summary="check the audit log's hash chain for tampering", effect="read", online=False,
    example="verify the audit log")
