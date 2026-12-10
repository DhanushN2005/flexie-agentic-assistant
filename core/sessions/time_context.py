"""One short line with the local date, weekday, time and timezone, so the model resolves "tomorrow" and "this friday".

Gives the model the wall clock and the timezone in the prompt instead of letting it guess.
"""
from __future__ import annotations

import datetime as _dt


def _tz_text(now: _dt.datetime) -> str:
    try:
        aware = now if now.tzinfo else now.astimezone()
        name = (aware.tzname() or "").strip()
        off = aware.utcoffset()
        if off is None:
            return name
        mins = int(off.total_seconds() // 60)
        sign = "+" if mins >= 0 else "-"
        utc = f"UTC{sign}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"
        return f"{name} ({utc})" if name and name != utc else utc
    except Exception:  # noqa: BLE001
        return ""


def now_text(now: _dt.datetime | None = None) -> str:
    """'Tuesday 2026-12-08 14:05 India Standard Time (UTC+05:30)'. Never raises."""
    try:
        now = now or _dt.datetime.now()
        tz = _tz_text(now)
        return now.strftime("%A %Y-%m-%d %H:%M") + (f" {tz}" if tz else "")
    except Exception:  # noqa: BLE001
        return ""


def time_context_line(now: _dt.datetime | None = None) -> str:
    text = now_text(now)
    return f"Current local date and time: {text}." if text else ""
