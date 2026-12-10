"""Loop guard for the agent loop: stop degenerate tool-calling before it burns the step budget.

Three checks, all scoped to ONE agent run (make a new guard per run):

* identical calls -- the same tool with the same (canonical JSON) arguments may run ``max_identical_calls`` times;
  the next identical attempt is blocked;
* alternation -- an A-B-A-B (or A-B-C-A-B-C) cycle of full call signatures is blocked at the point it closes;
* polling -- tools that only look at state ("status", "check", "wait", ...) get ``poll_budget`` calls in total,
  whatever their arguments, so "is it done yet?" cannot spin forever.

A blocked call is never executed. The caller feeds the model ``verdict.message`` as the tool result; once
``should_abort()`` is true (the model kept looping after being told) the caller ends the run.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

# Tool names that read like "look at the state again" -- the repeat-prone kind.
_POLL_NAME = re.compile(r"(?:^|[_.\-])(?:status|poll|wait|check|progress|watch|ping|refresh)(?:$|[_.\-])", re.I)


@dataclass(frozen=True)
class LoopVerdict:
    blocked: bool = False
    kind: str = ""          # "identical" | "alternation" | "poll" ("" when allowed)
    reason: str = ""

    @property
    def message(self) -> str:
        """Short tool result shown to the model in place of the call's output."""
        if not self.blocked:
            return ""
        return (f"blocked - {self.reason} The call was NOT run. Do something different with the results you "
                f"already have, or finish with {{\"final\": ...}}.")


def canonical_args(args) -> str:
    """Stable JSON for the arguments: key order and whitespace never make two equal calls look different."""
    try:
        return json.dumps(args if args is not None else {}, sort_keys=True, separators=(",", ":"), default=str,
                          ensure_ascii=False)
    except (TypeError, ValueError):
        return repr(args)


def call_signature(tool_name: str, args) -> str:
    raw = f"{tool_name}\x00{canonical_args(args)}"
    return hashlib.sha256(raw.encode("utf-8", "replace")).hexdigest()[:16]


def is_polling_tool(tool_name: str, tool=None) -> bool:
    """A tool marked ``polling = True`` or named like a status/poll/wait check."""
    flag = getattr(tool, "polling", None) if tool is not None else None
    if isinstance(flag, bool):
        return flag
    return bool(_POLL_NAME.search(tool_name or ""))


class LoopGuard:
    def __init__(self, max_identical_calls: int = 3, poll_budget: int = 4, max_blocks: int = 2,
                 cycle_lengths: tuple[int, ...] = (2, 3)):
        self.max_identical_calls = max(1, int(max_identical_calls))
        self.poll_budget = max(1, int(poll_budget))
        self.max_blocks = max(1, int(max_blocks))
        self.cycle_lengths = tuple(n for n in cycle_lengths if n >= 2)
        self._counts: dict[str, int] = {}
        self._poll_counts: dict[str, int] = {}
        self._sequence: list[str] = []
        self.blocks = 0

    def count(self, tool_name: str, args) -> int:
        """How many times this exact call has been allowed to run so far."""
        return self._counts.get(call_signature(tool_name, args), 0)

    def _closes_cycle(self, seq: list[str]) -> int:
        for n in self.cycle_lengths:
            if len(seq) < 2 * n:
                continue
            tail, prev = seq[-n:], seq[-2 * n:-n]
            if tail == prev and len(set(tail)) == n:      # n distinct calls repeated in the same order
                return n
        return 0

    def check(self, tool_name: str, args, tool=None) -> LoopVerdict:
        """Record an attempted call and say whether it may run. Blocked attempts are counted too."""
        sig = call_signature(tool_name, args)
        seq = self._sequence + [sig]
        verdict = LoopVerdict()
        if self._counts.get(sig, 0) >= self.max_identical_calls:
            verdict = LoopVerdict(True, "identical",
                                  f"'{tool_name}' was already called {self._counts[sig]} times with these exact arguments.")
        elif self._closes_cycle(seq):
            verdict = LoopVerdict(True, "alternation", "the same calls keep alternating in a cycle.")
        elif is_polling_tool(tool_name, tool) and self._poll_counts.get(tool_name, 0) >= self.poll_budget:
            verdict = LoopVerdict(True, "poll", f"'{tool_name}' was already checked {self.poll_budget} times.")

        self._sequence = seq[-12:]
        if verdict.blocked:
            self.blocks += 1
            return verdict
        self._counts[sig] = self._counts.get(sig, 0) + 1
        if is_polling_tool(tool_name, tool):
            self._poll_counts[tool_name] = self._poll_counts.get(tool_name, 0) + 1
        return verdict

    def should_abort(self) -> bool:
        """The model was told a call was blocked and kept looping anyway."""
        return self.blocks >= self.max_blocks

    def reset(self) -> None:
        self._counts.clear()
        self._poll_counts.clear()
        self._sequence.clear()
        self.blocks = 0
