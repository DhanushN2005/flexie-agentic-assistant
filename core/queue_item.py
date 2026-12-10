"""Commands put on the orchestrator queue by something other than the user carry where they came from.

A plain ``str`` subclass, so every existing consumer keeps working; ``getattr(cmd, "source", "user")`` tells the
controller not to treat an automation, a schedule, a macro step or a retired worker's re-queued call as the user's
answer to an open question ("yes", "send it", "cancel").
"""
from __future__ import annotations


class QueuedCommand(str):
    source: str = "user"

    def __new__(cls, text: str, source: str = "user"):
        obj = super().__new__(cls, text)
        obj.source = source
        return obj


def tagged(text: str, source: str) -> QueuedCommand:
    return QueuedCommand(text, source)


def source_of(cmd) -> str:
    return str(getattr(cmd, "source", "user") or "user")
