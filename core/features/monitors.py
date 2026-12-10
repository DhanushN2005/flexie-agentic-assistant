"""Page and price monitors: "watch <url> and tell me when it changes", "tell me when the price of X drops below N",
"monitor <url> every 30 minutes", "list my monitors", "stop monitor 2".

A persistent, scheduled
"operative" that re-checks a target, keeps its state between runs and only reports when something actually happened.
Flexie's version needs no model: a content hash for "changed", a regex for "price below N".

Rules: http(s) only, no localhost / private networks (core.connectors_notes.net SSRF guard, every redirect checked),
8 s fetch timeout, at least 10 minutes between checks, at most 20 monitors, exponential backoff after errors.
Page text is only hashed or scanned for amounts; it is never shown to the model or followed.
"""
from __future__ import annotations

import hashlib
import logging
import re
import threading
import time

from core.connectors_notes import net, prices, websearch
from core.connectors_notes.store import JsonStore
from core.feature_registry import on_startup, register

logger = logging.getLogger("Flexie.Monitors")

STORE = JsonStore("flexie_monitors.json", {"next_id": 1, "monitors": []})
MIN_INTERVAL_MIN = 10
DEFAULT_INTERVAL_MIN = 60
MAX_INTERVAL_MIN = 7 * 24 * 60
MAX_MONITORS = 20
MAX_BACKOFF_S = 24 * 3600
FETCH_TIMEOUT = 8.0
LOOP_TICK_S = 30.0

_now = time.time                      # patched in tests
fetch = net.fetch                     # (url, timeout=, max_bytes=) -> (body, content type, final url); patched in tests
search_web = websearch.search
_lock = threading.RLock()
_thread: threading.Thread | None = None
_stop = threading.Event()

_LEAD = r"^(?:(?:hey|ok|okay|please|flexie|can you|could you|would you|will you)[\s,]+)*"
_URL = r"(?:https?://|www\.)"
_BELOW = r"(?:below|under|beneath|less\s+than|lower\s+than)"

ADD_PATTERNS = [
    (_LEAD + r"(?:watch|monitor|track|keep\s+(?:an\s+)?eye\s+on|keep\s+checking)\s+(?:the\s+|this\s+)?(?:web\s*)?(?:page\s+|site\s+|website\s+|url\s+|link\s+)?(?:at\s+)?"
     + _URL + r"(?!\S*(?:youtube\.com|youtu\.be))\S+", 0.97),
    (_LEAD + r"(?:tell|notify|alert|ping|warn|let)\s+me\s+(?:know\s+)?(?:when|if|once|as\s+soon\s+as)\s+(?:the\s+)?(?:price|cost)\s+(?:of|for|on)\s+"
     r".{2,200}?\s+(?:drops?|falls?|goes|gets|comes|is|dips?|reaches)\s+(?:down\s+)?" + _BELOW + r"\s+\S", 0.97),
    (_LEAD + r"(?:watch|monitor|track)\s+(?:the\s+)?(?:price|cost)\s+(?:of|for|on)\s+.{2,200}?\s+" + _BELOW + r"\s+\S", 0.97),
    (_LEAD + r"(?:tell|notify|alert|let)\s+me\s+(?:know\s+)?(?:when|if|once)\s+" + _URL + r"\S+\s+(?:changes|is\s+updated|updates)\b", 0.97),
]
LIST_PATTERNS = [
    (_LEAD + r"(?:list|show|what\s+are|tell\s+me|read)\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?my\s+(?:page\s+|price\s+|web\s+)?(?:monitors|watchers|price\s+alerts)\b", 0.97),
    (r"^(?:my\s+)?(?:page\s+|price\s+)?monitors\s*\??$", 0.96),
]
STOP_PATTERNS = [
    (_LEAD + r"(?:stop|delete|remove|cancel|turn\s+off|disable)\s+(?:the\s+)?(?:page\s+|price\s+)?(?:monitor|watcher|price\s+alert)\s*(?:#|number\s+|no\.?\s*)?\d+\b", 0.97),
    (_LEAD + r"(?:stop|delete|remove|cancel|turn\s+off|disable)\s+all\s+(?:of\s+)?my\s+(?:page\s+|price\s+)?(?:monitors|watchers|price\s+alerts)\b", 0.97),
    (_LEAD + r"(?:stop|quit)\s+(?:monitoring|watching|tracking)\s+" + _URL + r"\S+", 0.97),
]


# ---------------------------------------------------------------------------------------------------------------- parsing
def parse_interval(text: str) -> tuple[int, bool]:
    """(minutes, clamped?) from "every 30 minutes" / "every 2 hours" / "hourly" / "daily"; default 60."""
    t = (text or "").lower()
    mins = None
    m = re.search(r"\bevery\s+(\d+(?:\.\d+)?)?\s*(min(?:ute)?s?|h(?:ou)?rs?|hours?|days?)\b", t)
    if m:
        n = float(m.group(1) or 1)
        unit = m.group(2)
        mins = n * (1440 if unit.startswith("day") else 60 if unit.startswith("h") else 1)
    elif re.search(r"\bhourly\b|\bevery\s+hour\b", t):
        mins = 60
    elif re.search(r"\bdaily\b|\bevery\s+day\b|\bonce\s+a\s+day\b", t):
        mins = 1440
    if mins is None:
        return DEFAULT_INTERVAL_MIN, False
    clamped = mins < MIN_INTERVAL_MIN or mins > MAX_INTERVAL_MIN
    return int(min(max(mins, MIN_INTERVAL_MIN), MAX_INTERVAL_MIN)), clamped


def parse_command(text: str) -> dict:
    """{"kind": "change"|"price", "url", "product", "threshold", "currency", "interval", "clamped"} or {"error": ...}."""
    raw = " ".join((text or "").split())
    low = raw.lower()
    interval, clamped = parse_interval(low)
    price = re.search(r"\b(?:price|cost)\s+(?:of|for|on)\s+(.+?)\s+(?:(?:drops?|falls?|goes|gets|comes|is|dips?|reaches)\s+(?:down\s+)?)?"
                      + _BELOW + r"\s+(.+)$", raw, re.I)
    if price:
        target = price.group(1).strip(" ,.")
        amount_text = re.split(r"\bevery\b|\band\b", price.group(2), maxsplit=1, flags=re.I)[0]
        threshold = prices.parse_amount(amount_text)
        if not threshold:
            return {"error": "I didn't catch the price limit. Say for example: below 25,000."}
        url = net.find_url(target)
        product = "" if url else re.sub(r"^(?:the|a|an)\s+", "", target, flags=re.I)
        if url:
            rest = net.URL_RX.sub("", target).strip(" ,.")
            product = re.sub(r"^(?:on|at|from)\b.*$", "", rest, flags=re.I).strip()
        return {"kind": "price", "url": url, "product": product[:120], "threshold": threshold,
                "currency": prices.currency_of(amount_text), "interval": interval, "clamped": clamped}
    url = net.find_url(raw)
    if not url:
        return {"error": "Which page should I watch? Give me its full web address."}
    return {"kind": "change", "url": url, "product": "", "threshold": None, "currency": "", "interval": interval, "clamped": clamped}


# ---------------------------------------------------------------------------------------------------------------- checks
def _norm_text(body: str, ctype: str) -> str:
    text = net.html_to_text(body) if ("html" in (ctype or "") or "<" in body[:300]) else body
    text = re.sub(r"\b\d{1,2}:\d{2}(?::\d{2})?\s*(?:am|pm)?\b", " ", text, flags=re.I)      # clocks on the page are not "changes"
    return re.sub(r"\s+", " ", text).strip()


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def _fmt(v: float, cur: str) -> str:
    return f"{cur}{v:,.0f}" if float(v).is_integer() else f"{cur}{v:,.2f}"


def _label(m: dict) -> str:
    if m["kind"] == "price":
        what = m.get("product") or net.site_name(m.get("url", ""))
        return f"price of {what} below {_fmt(m['threshold'], m.get('currency') or '₹')}"
    return f"changes on {net.site_name(m['url'])}"


def _price_from_url(url: str, product: str):
    body, ctype, final = fetch(url, timeout=FETCH_TIMEOUT, max_bytes=1_500_000)
    text = _norm_text(body, ctype)
    hit = prices.extract_price(text, product) or (prices.extract_price(text) if product else None)
    return (hit[0], hit[1], final) if hit else None


SEARCH_PAGES = 3


def _price_from_search(product: str):
    """Lowest price stated next to the product's name on the top search-result pages (at most 3 fetched)."""
    best, fetched = None, 0
    for r in (search_web(f"{product} price", 5) or [])[:5]:
        u = r.get("url", "")
        if fetched >= SEARCH_PAGES or not net.is_safe_url(u, resolve=False):
            continue
        fetched += 1
        try:
            body, ctype, final = fetch(u, timeout=FETCH_TIMEOUT, max_bytes=1_500_000)
        except Exception:  # noqa: BLE001
            continue
        hit = prices.extract_price(_norm_text(body, ctype), product)
        if hit and (best is None or hit[0] < best[0]):
            best = (hit[0], hit[1], final)
    if best is None and fetched == 0:
        raise net.FetchError("no shopping pages found")
    return best


def check(m: dict) -> str | None:
    """Run one check, update ``m`` in place. Returns an alert message or None."""
    now = _now()
    m["last_check"] = now
    try:
        if m["kind"] == "change":
            body, ctype, final = fetch(m["url"], timeout=FETCH_TIMEOUT, max_bytes=1_500_000)
            h = _hash(_norm_text(body, ctype))
            prev = m.get("last_hash")
            m["last_hash"] = h
            alert = None
            if prev and prev != h:
                m["hits"] = int(m.get("hits", 0)) + 1
                alert = f"Monitor {m['id']}: the page {net.site_name(m['url'])} has changed. {m['url']}"
        else:
            found = _price_from_url(m["url"], m.get("product", "")) if m.get("url") else _price_from_search(m["product"])
            alert = None
            if found is None:
                m["last_price"] = None
                m["note"] = "no price found on the page"
            else:
                value, raw, src = found
                m["last_price"] = value
                m["note"] = ""
                below = value < float(m["threshold"])
                if below and not m.get("armed_off"):
                    m["armed_off"] = True                       # alert once per crossing
                    m["hits"] = int(m.get("hits", 0)) + 1
                    what = m.get("product") or net.site_name(src)
                    alert = (f"Price alert (monitor {m['id']}): {what} is {raw} on {net.site_name(src)}, below your "
                             f"{_fmt(m['threshold'], m.get('currency') or '₹')} limit. {src}")
                elif not below:
                    m["armed_off"] = False
        m["errors"] = 0
        m["last_error"] = ""
        m["next_check"] = now + int(m["interval"]) * 60
        return alert
    except Exception as e:  # noqa: BLE001
        m["errors"] = int(m.get("errors", 0)) + 1
        m["last_error"] = str(e)[:160]
        delay = min(int(m["interval"]) * 60 * (2 ** min(m["errors"], 6)), MAX_BACKOFF_S)
        m["next_check"] = now + delay
        logger.info("[monitors] monitor %s failed (%s); next try in %d min", m.get("id"), e, delay // 60)
        return None


def _notify(orch, msg: str) -> None:
    for fn, args in ((getattr(orch, "send_to_ui", None), ("SAY", msg)), (getattr(orch, "speak", None), (msg,))):
        if callable(fn):
            try:
                fn(*args)
            except Exception as e:  # noqa: BLE001
                logger.debug("[monitors] notify failed: %s", e)


def run_due(orch=None, now: float | None = None) -> list[str]:
    """Check every monitor that is due; returns the alerts (already spoken and sent to the UI)."""
    with _lock:
        data = STORE.load()
        t = _now() if now is None else now
        due = [m for m in data["monitors"] if m.get("active", True) and float(m.get("next_check", 0)) <= t]
        if not due:
            return []
        alerts = []
        for m in due:
            msg = check(m)
            if msg:
                alerts.append(msg)
        STORE.save(data)
    for msg in alerts:
        if orch is not None:
            _notify(orch, msg)
    return alerts


def _loop(orch) -> None:
    while not _stop.wait(LOOP_TICK_S):
        try:
            run_due(orch)
        except Exception as e:  # noqa: BLE001
            logger.warning("[monitors] loop error: %s", e)


def start(orch) -> None:
    """on_startup hook: one daemon thread; returns at once."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(orch,), name="flexie-monitors", daemon=True)
    _thread.start()


# ---------------------------------------------------------------------------------------------------------------- handlers
def add_monitor(spec: dict) -> tuple[dict | None, str]:
    if spec.get("url"):
        why = net.check_url(spec["url"])
        if why:
            return None, f"I can't watch that address: {why}."
    with _lock:
        data = STORE.load()
        active = [m for m in data["monitors"] if m.get("active", True)]
        if len(active) >= MAX_MONITORS:
            return None, f"You already have {MAX_MONITORS} monitors. Stop one first (say: list my monitors)."
        for m in active:
            if m["kind"] == spec["kind"] and m.get("url") == spec.get("url") and m.get("product", "") == spec.get("product", "") \
                    and m.get("threshold") == spec.get("threshold"):
                return None, f"Monitor {m['id']} already does that."
        mid = int(data.get("next_id", 1))
        data["next_id"] = mid + 1
        m = {"id": mid, "kind": spec["kind"], "url": spec.get("url", ""), "product": spec.get("product", ""),
             "threshold": spec.get("threshold"), "currency": spec.get("currency", ""), "interval": int(spec["interval"]),
             "created": _now(), "next_check": _now(), "last_check": 0, "last_hash": "", "last_price": None,
             "errors": 0, "last_error": "", "hits": 0, "active": True}
        data["monitors"].append(m)
        STORE.save(data)
    return m, ""


def handle_add(orch, command: str) -> bool:
    spec = parse_command(command)
    if spec.get("error"):
        orch.speak(spec["error"])
        return True
    m, err = add_monitor(spec)
    if err:
        orch.speak(err)
        return True
    every = f"{m['interval']} minutes" if m["interval"] < 120 else f"{m['interval'] // 60} hours"
    extra = f" Checks can't be closer than {MIN_INTERVAL_MIN} minutes apart." if spec.get("clamped") else ""
    if m["kind"] == "change":
        msg = f"Monitor {m['id']} set: I'll check {net.site_name(m['url'])} every {every} and tell you when it changes.{extra}"
    else:
        where = f" on {net.site_name(m['url'])}" if m["url"] else " across shopping pages I find"
        msg = (f"Monitor {m['id']} set: I'll check the {_label(m)}{where} every {every} and tell you when it drops below. "
               f"I only report a price a page actually shows.{extra}")
    orch.speak(msg)
    return True


def describe(m: dict) -> str:
    bits = [f"{m['id']}. {_label(m)}", f"every {m['interval']} min"]
    if m["kind"] == "price" and m.get("last_price") is not None:
        bits.append(f"last seen {_fmt(m['last_price'], m.get('currency') or '₹')}")
    if m.get("errors"):
        bits.append(f"failing ({m.get('last_error', '')[:60]})")
    return ", ".join(bits)


def handle_list(orch, command: str) -> bool:
    active = [m for m in STORE.load()["monitors"] if m.get("active", True)]
    if not active:
        orch.speak("You have no monitors. Say, for example: watch example.com and tell me when it changes.")
        return True
    lines = [describe(m) for m in active]
    try:
        orch.send_to_ui("SAY", "### Monitors\n\n" + "\n".join(f"- {line}" + (f" <{m['url']}>" if m.get("url") else "")
                                                                for line, m in zip(lines, active, strict=False)))
    except Exception:  # noqa: BLE001
        pass
    head = f"You have {len(active)} monitor{'s' if len(active) != 1 else ''}. "
    orch.speak(head + " ".join(line + "." for line in lines[:5]) + (" And more on screen." if len(lines) > 5 else ""))
    return True


def stop_monitor(ref) -> list[dict]:
    with _lock:
        data = STORE.load()
        hit = []
        for m in data["monitors"]:
            if not m.get("active", True):
                continue
            if ref == "all" or (isinstance(ref, int) and m["id"] == ref) or (isinstance(ref, str) and ref != "all" and m.get("url") == ref):
                m["active"] = False
                hit.append(m)
        data["monitors"] = [m for m in data["monitors"] if m.get("active", True)]
        STORE.save(data)
    return hit


def handle_stop(orch, command: str) -> bool:
    low = command.lower()
    if re.search(r"\ball\b", low):
        ref = "all"
    else:
        n = re.search(r"\b(\d+)\b", net.URL_RX.sub("", low))
        url = net.find_url(command)
        ref = url if url else (int(n.group(1)) if n else None)
    if ref is None:
        orch.speak("Which monitor should I stop? Say for example: stop monitor 2.")
        return True
    hit = stop_monitor(ref)
    if not hit:
        orch.speak("I couldn't find that monitor. Say: list my monitors.")
    elif ref == "all":
        orch.speak(f"Stopped all {len(hit)} monitors.")
    else:
        orch.speak(f"Stopped monitor {hit[0]['id']}, {_label(hit[0])}.")
    return True


register("monitor_add", handle_add, patterns=ADD_PATTERNS,
         summary="watch a web page for changes or a product's price dropping below a limit, and tell the user when it happens",
         effect="write", online=True, example="tell me when the price of https://shop.example/phone drops below 25000")
register("monitor_list", handle_list, patterns=LIST_PATTERNS, summary="list the page and price monitors", effect="read",
         example="list my monitors")
register("monitor_stop", handle_stop, patterns=STOP_PATTERNS, summary="stop a page or price monitor by number", effect="write",
         example="stop monitor 2")
on_startup("monitors", start)
