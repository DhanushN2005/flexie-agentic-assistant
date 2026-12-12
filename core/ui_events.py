"""Small structured messages for Flexie's screens (popup + dashboard): command turns, follow-up suggestions,
undo availability, agent steps and result cards. Everything here is best-effort: a UI that is closed or old
simply ignores the tags, and nothing in the command path ever fails because of them."""
from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger("Flexie.UIEvents")

# What people usually do next, by the intent that just ran (shown as one-tap chips under the answer).
SUGGESTIONS: dict[str, list[str]] = {
    "play_youtube": ["next song", "pause", "volume 30"],
    "youtube": ["next song", "pause", "what song is this"],
    "media": ["volume up", "volume down", "mute"],
    "model3d_create": ["make it bigger", "change the colour to blue", "undo the last 3d change"],
    "model3d_edit": ["make it bigger", "undo the last 3d change", "open my 3d models"],
    "model3d_molecule": ["show me the 3d structure of caffeine", "open my 3d models"],
    "weather": ["weather tomorrow", "remind me to take an umbrella at 8 am"],
    "remind_me": ["what are my reminders"],
    "alarm": ["what are my reminders"],
    "list_reminders": ["remind me in 10 minutes to stretch"],
    "research": ["tell me more", "save that as a note"],
    "search": ["tell me more", "save that as a note"],
    "deep_research": ["save that as a note", "summarize that"],
    "wiki": ["tell me more"],
    "news": ["tell me more about the first one"],
    "mail_check": ["read the latest email", "summarize my mail"],
    "check_mail": ["read the latest email", "summarize my mail"],
    "mail_read": ["reply to it", "read the next one"],
    "dev_build": ["status of the build", "open the project"],
    "build_project": ["status of the build", "open the project"],
    "coding_agent": ["status of the coding agent", "what prompt did you give it"],
    "job_status": ["open the project", "fix the build"],
    "app_op": ["close it", "take a screenshot"],
    "vision_analyze": ["take a screenshot", "read the text on my screen"],
    "vision_capture": ["what's on my screen"],
    "calc": ["convert 5 km to miles"],
    "translate": ["read it aloud"],
    "take_note": ["show my notes"],
    "todo_list": ["add buy milk to my todo list"],
    "voice_mute": ["voice on"],
    "voice_unmute": ["mute for 5 minutes"],
    "status": ["check your health"],
}


def send(orch, tag: str, payload) -> None:
    try:
        orch.send_to_ui(tag, payload if isinstance(payload, str) else json.dumps(payload, separators=(",", ":")))
    except Exception as e:  # noqa: BLE001 - a screen must never break a command
        logger.debug("ui event %s failed: %s", tag, e)


TURN_LOG_MAX = 200          # lines kept in the turn log (each about 1 KB at most)


def turn_log_path() -> str:
    import os
    return os.getenv("FLEXIE_TURNS_LOG") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "workspace", ".flexie_turns.jsonl")


def _log_turn(rec: dict) -> None:
    """Append one finished command (what was asked, each step with its time, result) for the dashboard."""
    import os
    path = turn_log_path()
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        lines = []
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                lines = f.read().splitlines()[-(TURN_LOG_MAX - 1):]
        lines.append(json.dumps(rec, separators=(",", ":"), default=str))
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
    except OSError as e:
        logger.debug("turn log not written: %s", e)


def turn_start(orch, cmd: str) -> int:
    orch._ui_turn = getattr(orch, "_ui_turn", 0) + 1
    orch._ui_turn_t0 = time.time()
    orch._last_intent = ""
    orch._ui_turn_rec = {"id": orch._ui_turn, "cmd": str(cmd)[:300], "t": round(time.time(), 2), "steps": [], "cards": []}
    send(orch, "TURN", {"phase": "start", "id": orch._ui_turn, "cmd": str(cmd)[:300], "t": int(time.time())})
    return orch._ui_turn


def turn_end(orch, ok: bool) -> None:
    tid = getattr(orch, "_ui_turn", 0)
    intent = getattr(orch, "_last_intent", "") or ""
    ms = int((time.time() - getattr(orch, "_ui_turn_t0", time.time())) * 1000)
    send(orch, "TURN", {"phase": "end", "id": tid, "ok": bool(ok), "ms": ms, "intent": intent})
    rec = getattr(orch, "_ui_turn_rec", None)
    if isinstance(rec, dict) and rec.get("id") == tid:
        rec.update(ok=bool(ok), ms=ms, intent=intent)
        _log_turn(rec)
        orch._ui_turn_rec = None
    chips = SUGGESTIONS.get(intent, [])
    if chips and ok:
        send(orch, "SUGGEST", {"id": tid, "items": chips[:3]})


def step(orch, n: int, label: str, status: str) -> None:
    """status: running | ok | failed"""
    send(orch, "STEP", {"id": getattr(orch, "_ui_turn", 0), "n": n, "label": str(label)[:120], "status": status})
    rec = getattr(orch, "_ui_turn_rec", None)
    if isinstance(rec, dict) and len(rec["steps"]) < 40:
        t = round(time.time() - rec["t"], 2)
        same = next((s for s in rec["steps"] if s["n"] == n), None)
        if same is None:
            rec["steps"].append({"n": n, "label": str(label)[:120], "status": status, "at": t, "end": t})
        else:
            same.update(status=status, end=t, label=str(label)[:120] or same["label"])


def card(orch, kind: str, title: str, body: str = "", actions: list[dict] | None = None, icon: str = "",
         image: str = "") -> None:
    """A result card. actions: [{"label": "Open viewer", "cmd": "open the 3d model"} | {"label": ..., "open": path}].
    image: a local picture shown inside the card (a screenshot, a 3D thumbnail, a snip)."""
    data = {"id": getattr(orch, "_ui_turn", 0), "kind": kind, "title": str(title)[:120],
            "body": str(body)[:400], "icon": icon, "actions": (actions or [])[:4]}
    if image:
        data["image"] = str(image)
    send(orch, "CARD", data)
    rec = getattr(orch, "_ui_turn_rec", None)
    if isinstance(rec, dict) and len(rec["cards"]) < 6:
        rec["cards"].append(str(title)[:120])


def media(orch, title: str, state: str) -> None:
    """The popup's mini player. state: playing | paused | stopped"""
    send(orch, "MEDIA", {"title": str(title or "")[:90], "state": state})
