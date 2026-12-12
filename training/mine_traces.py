"""Mine CANDIDATE Laya training rows from Flexie's own logs (what the user really said and what happened).

    PYTHONPATH=. python -m training.mine_traces                  # writes training/data_candidates/mined_<date>.jsonl
    PYTHONPATH=. python -m training.mine_traces --dry-run        # summary only

Turns interaction traces into supervised examples with outcome-based label hints.

Sources (read-only): flexie_activity.log ("[ROUTING] Input: '...' | Intent: X | Confidence: c"), flexie_telemetry.log
(one JSON line per command: cmd, status, error) and flexie_perf.jsonl (cmd, intent, ok). Output rows use the schema of
training/data_clean/{train,val,test}.jsonl ({"text", "intent", "command", "exact", "translator"}) plus review fields:

    source        "mined"
    label_hint    {"router_intent", "confidence", "outcome": ok|failed|unknown, "corrected", "corrected_by"}
    needs_review  True unless the router was confident (>= 0.9), the command worked and the user did not correct it;
                  then "intent" is the router's label, otherwise "intent" is "" (a person must label it).
                  A command with no routing line (telemetry only) is routed again with today's keyword router
                  (as training/real_data.py does); pass --no-route to skip that.

Nothing is written into the training splits: a person reviews the candidates and moves good rows into
training/data/*.jsonl, which goes through make_dataset / clean_data as usual.

Privacy (same filter as training/real_data.py, plus placeholders instead of dropping): links -> {url},
e-mail addresses -> {email}, phone numbers / long digit runs -> {number}, a person named after call / message / text /
email / tell / remind -> {name}. Rows that still look secret (password, token, api key, otp, pin ...) are dropped.
Dedupe: against every phrase in training/data and training/data_clean, earlier mined files, and the private holdout
(training/data_private/real_holdout.jsonl): a holdout phrase is NEVER emitted, so it can never leak into training.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from training.real_data import (  # noqa: E402  (reuse real_data's normalisation + privacy filter)
    SKIP_INTENTS,
    _clean,
)

CONFIDENT = 0.9
CORRECTION_WINDOW = 120.0           # seconds: "no I meant ..." must follow the command it corrects
JOIN_WINDOW = 120.0                 # seconds: a telemetry / perf record belongs to the routing line it follows

_ROUTING = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)[,.](\d+).*?\[ROUTING\] Input: '(.*)' \| Intent: ([\w\-]+) \| "
                      r"Confidence: ([\d.]+)")
_CORRECTION = re.compile(r"^(?:no[,.!]?\s+)?(?:that'?s\s+|that\s+is\s+|you(?:'re|\s+are)\s+)?(?:wrong|incorrect|not\s+(?:it|that|what\s+i\s+(?:meant|asked|said)))\b"
                         r"|^no[,.!]?\s+i\s+(?:meant|said|asked)\b|^i\s+(?:meant|said)\b|^not\s+that\b", re.I)
_MEANT = re.compile(r"\bi\s+(?:meant|said|asked(?:\s+for)?)\s*[:,]?\s*(.+)$", re.I)
_WAKE = re.compile(r"^(?:(?:hey|ok|okay|hi)\s+)?flex+ie+[,!.]?\s+", re.I)
_FAILED_STATUS = {"failed", "error", "blocked"}

# placeholders
_URL = re.compile(r"https?://\S+|\bwww\.\S+", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{7,}\d")
_LONGNUM = re.compile(r"\b\d{5,}\b")
_NAME_AFTER = re.compile(r"\b((?:call|phone|ring|message|text|msg|whatsapp|ping|email|mail|tell|remind|invite|meet|"
                         r"send(?:\s+(?:a\s+)?(?:message|mail|email|text))?)\s+(?:to\s+)?)([A-Za-z][a-z'\-]{1,20})\b")
_NOT_NAMES = set("""me my mine you your him her them us everyone everybody all the a an this that these those it its
mom mum dad mother father brother sister wife husband boss team someone somebody back again now later today tomorrow
tonight about on at in for with and or to from up down out off how what when where why who which whether if please
quickly here there yes no myself yourself i we they he she new reminder alarm""".split())


def normalise(text: str) -> str:
    """Key used for dedupe: lowercase, no wake word, no wrapping quotes, single spaces, no end punctuation."""
    t = re.sub(r"\s+", " ", str(text or "")).strip().strip("\"'`").strip()
    t = _WAKE.sub("", t)
    return re.sub(r"[\s.!?,;:]+$", "", t).lower().strip("\"' ")


def placeholders(text: str) -> str:
    t = _URL.sub("{url}", text)
    t = _EMAIL.sub("{email}", t)
    t = _PHONE.sub("{number}", t)
    t = _LONGNUM.sub("{number}", t)

    def _name(m):
        word = m.group(2)
        return m.group(0) if word.lower() in _NOT_NAMES or word.startswith("{") else m.group(1) + "{name}"
    return _NAME_AFTER.sub(_name, t)


def private_text(text: str) -> str | None:
    """Placeholdered, normalised text that passes real_data's privacy filter; None when the row must be dropped."""
    t = placeholders(re.sub(r"\s+", " ", str(text or "")).strip().strip("\"'`").strip())
    t = _WAKE.sub("", t)
    return _clean(t)


# ------------------------------------------------------------------ reading the logs
@dataclass
class Event:
    ts: float
    text: str
    intent: str = ""
    conf: float = 0.0
    outcome: str = "unknown"           # ok | failed | unknown
    corrected: bool = False
    corrected_by: str = ""
    sources: set = field(default_factory=set)


def _parse_ts(s: str) -> float | None:
    try:
        return datetime.fromisoformat(str(s).replace("Z", "")).timestamp()
    except (TypeError, ValueError):
        try:
            return float(s)
        except (TypeError, ValueError):
            return None


def read_activity(path: Path) -> list[Event]:
    out = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if "[ROUTING] Input:" not in line:
                    continue
                m = _ROUTING.search(line.rstrip("\n"))
                if not m:
                    continue
                ts = _parse_ts(m.group(1))
                if ts is None:
                    continue
                out.append(Event(ts + int(m.group(2)) / 1000.0, m.group(3), m.group(4), float(m.group(5)), sources={"activity"}))
    except OSError:
        pass
    return out


def _read_jsonl(path: Path) -> list[dict]:
    rows = []
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if isinstance(r, dict):
                    rows.append(r)
    except OSError:
        pass
    return rows


def _attach(index: dict, ts: float, text: str) -> Event | None:
    best = None
    for e in index.get(normalise(text), ()):
        if abs(e.ts - ts) <= JOIN_WINDOW and (best is None or abs(e.ts - ts) < abs(best.ts - ts)):
            best = e
    return best


def merge(events: list[Event], telemetry: list[dict], perf: list[dict]) -> list[Event]:
    """Join outcome records onto routing events (or add them as their own events when no routing line exists)."""
    index: dict[str, list] = {}
    for e in events:
        index.setdefault(normalise(e.text), []).append(e)
    for r in telemetry:
        ts, text = _parse_ts(r.get("ts")), r.get("cmd") or ""
        if ts is None or not text:
            continue
        status = str(r.get("status") or "").lower()
        outcome = "failed" if (status in _FAILED_STATUS or r.get("error")) else ("ok" if status == "success" else "unknown")
        e = _attach(index, ts, text)
        if e is None:
            e = Event(ts, text, sources=set())
            events.append(e)
            index.setdefault(normalise(text), []).append(e)
        e.sources.add("telemetry")
        if outcome == "failed" or e.outcome == "unknown":
            e.outcome = outcome
    for r in perf:
        ts, text = _parse_ts(r.get("ts")), r.get("cmd") or ""
        if ts is None or not text:
            continue
        e = _attach(index, ts, text)
        if e is None:
            e = Event(ts, text, intent=str(r.get("intent") or ""), sources=set())
            events.append(e)
            index.setdefault(normalise(text), []).append(e)
        e.sources.add("perf")
        if not e.intent and r.get("intent"):
            e.intent = str(r["intent"])
        if r.get("ok") is False:
            e.outcome = "failed"
        elif r.get("ok") is True and e.outcome == "unknown":
            e.outcome = "ok"
    events.sort(key=lambda e: e.ts)
    return events


def mark_corrections(events: list[Event]) -> list[Event]:
    """A command followed (within the window) by "wrong" / "no I meant X" was corrected by the user."""
    for prev, nxt in zip(events, events[1:], strict=False):
        if nxt.ts - prev.ts > CORRECTION_WINDOW or _CORRECTION.search(normalise(prev.text)):
            continue
        if _CORRECTION.search(normalise(nxt.text)):
            prev.corrected = True
            m = _MEANT.search(nxt.text)
            prev.corrected_by = m.group(1).strip() if m else ""
    return events


# ------------------------------------------------------------------ dedupe sources
def known_phrases(data_root: Path, holdout: Path | None, candidates_dir: Path | None, today_file: Path | None) -> tuple[set, set]:
    """(phrases already in the training data or earlier candidates, holdout phrases)."""
    known: set[str] = set()
    for folder in (data_root / "data", data_root / "data_clean"):
        for p in sorted(folder.glob("*.jsonl")) if folder.is_dir() else []:
            for r in _read_jsonl(p):
                for k in ("text", "command", "state"):
                    if isinstance(r.get(k), str) and r[k]:
                        known.add(normalise(r[k]))
                for para in r.get("paraphrases") or []:
                    if isinstance(para, str):
                        known.add(normalise(para))
    if candidates_dir is not None and candidates_dir.is_dir():
        for p in sorted(candidates_dir.glob("mined_*.jsonl")):
            if today_file is not None and p.resolve() == today_file.resolve():
                continue
            known.update(normalise(r.get("text", "")) for r in _read_jsonl(p))
    hold = {normalise(r.get("text", "")) for r in _read_jsonl(holdout)} if holdout is not None else set()
    known.discard("")
    hold.discard("")
    return known, hold


# ------------------------------------------------------------------ mining
def mine(events: list[Event], known: set, holdout: set, route=None) -> tuple[list[dict], Counter]:
    """``route(text) -> (intent, confidence)`` labels events that have no routing line (telemetry-only)."""
    stats: Counter = Counter()
    rows: dict[str, dict] = {}
    for e in events:
        stats["events"] += 1
        if _CORRECTION.search(normalise(e.text)):
            stats["skipped_correction_phrase"] += 1
            continue
        raw_key = normalise(e.text)
        if raw_key in holdout:
            stats["dropped_holdout"] += 1
            continue
        text = private_text(e.text)
        if text is None:
            stats["dropped_privacy_or_length"] += 1
            continue
        key = normalise(text)
        if key in holdout:
            stats["dropped_holdout"] += 1
            continue
        if key in known or raw_key in known:
            stats["dropped_known"] += 1
            continue
        if key in rows:
            r = rows[key]
            r["seen"] += 1
            hint = r["label_hint"]
            hint["corrected"] = hint["corrected"] or e.corrected
            if e.outcome == "failed":
                hint["outcome"] = "failed"
            stats["merged_duplicates"] += 1
            continue
        if not e.intent and route is not None:
            try:
                e.intent, e.conf = route(e.text)[:2]
                e.sources.add("router-now")
            except Exception:  # noqa: BLE001
                pass
        confident = e.conf >= CONFIDENT and e.intent and e.intent not in SKIP_INTENTS
        label = e.intent if (confident and e.outcome != "failed" and not e.corrected) else ""
        corrected_by = private_text(e.corrected_by) if e.corrected_by else None
        rows[key] = {
            "text": text, "intent": label, "command": "", "exact": False, "translator": False,
            "source": "mined", "needs_review": not label, "seen": 1,
            "label_hint": {"router_intent": e.intent or None, "confidence": round(e.conf, 3) if e.conf else None,
                           "outcome": e.outcome, "corrected": e.corrected, "corrected_by": corrected_by},
        }
    out = list(rows.values())
    for r in out:   # a duplicate that later failed / was corrected loses its automatic label
        h = r["label_hint"]
        if r["intent"] and (h["outcome"] == "failed" or h["corrected"]):
            r["intent"], r["needs_review"] = "", True
    stats["candidates"] = len(out)
    stats["labelled"] = sum(1 for r in out if r["intent"])
    stats["needs_review"] = sum(1 for r in out if r["needs_review"])
    stats["corrected"] = sum(1 for r in out if r["label_hint"]["corrected"])
    stats["failed"] = sum(1 for r in out if r["label_hint"]["outcome"] == "failed")
    return out, stats


def render_summary(stats: Counter, rows: list[dict], out_path: Path | None) -> str:
    lines = ["Mined candidate rows for Laya", "=============================",
             f"events read: {stats['events']}   candidates: {stats['candidates']}   "
             f"auto-labelled: {stats['labelled']}   need review: {stats['needs_review']}",
             f"corrected by the user: {stats['corrected']}   failed: {stats['failed']}",
             f"dropped: privacy/length {stats['dropped_privacy_or_length']}, already in data {stats['dropped_known']}, "
             f"holdout {stats['dropped_holdout']}, correction phrases {stats['skipped_correction_phrase']}, "
             f"repeats merged {stats['merged_duplicates']}"]
    per = Counter(r["intent"] or "(unlabelled)" for r in rows)
    if per:
        lines.append("per intent: " + ", ".join(f"{k} {v}" for k, v in per.most_common(12)))
    lines.append(f"written to: {out_path}" if out_path else "dry run: nothing written")
    lines.append("These are CANDIDATES: review them, then copy good rows into training/data/*.jsonl.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from utils.paths import data_file
    ap = argparse.ArgumentParser(description="Mine candidate Laya training rows from Flexie's logs")
    ap.add_argument("--activity", default=data_file("flexie_activity.log"))
    ap.add_argument("--telemetry", default=data_file("flexie_telemetry.log"))
    ap.add_argument("--perf", default=data_file("flexie_perf.jsonl"))
    ap.add_argument("--training-root", default=str(ROOT / "training"), help="folder holding data/ and data_clean/")
    ap.add_argument("--holdout", default=str(ROOT / "training" / "data_private" / "real_holdout.jsonl"))
    ap.add_argument("--out-dir", default=str(ROOT / "training" / "data_candidates"))
    ap.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-route", action="store_true", help="do not ask today's keyword router about unlabelled commands")
    args = ap.parse_args(argv)

    out_dir = Path(args.out_dir)
    out_path = out_dir / f"mined_{args.date}.jsonl"
    training_root = Path(args.training_root).resolve()
    if out_dir.resolve() in (training_root / "data", training_root / "data_clean"):
        print("Refusing to write candidates into a training split folder.", file=sys.stderr)
        return 2
    events = merge(read_activity(Path(args.activity)), _read_jsonl(Path(args.telemetry)), _read_jsonl(Path(args.perf)))
    mark_corrections(events)
    known, hold = known_phrases(training_root, Path(args.holdout), out_dir, out_path)
    route = None
    if not args.no_route:
        try:
            from core.router import IntentRouter
            route = IntentRouter().route
        except Exception as e:  # noqa: BLE001
            print("router not used:", e)
    rows, stats = mine(events, known, hold, route)
    if not args.dry_run:
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    print(render_summary(stats, rows, None if args.dry_run else out_path))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
