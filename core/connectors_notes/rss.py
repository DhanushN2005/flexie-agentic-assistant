"""RSS / Atom feeds: parse with feedparser when importable, else a minimal, entity-free xml.etree parser.

Feed list + "seen" ids + newest-first items.
Feed text is third-party data: titles are cleaned and length-capped and are only read out, never acted on.
"""
from __future__ import annotations

import hashlib
import html
import re
import time

from core.connectors_notes import net
from core.connectors_notes.store import JsonStore

STORE = JsonStore("flexie_feeds.json", {"feeds": []})
MAX_FEEDS = 30
MAX_SEEN = 300
MAX_ITEMS = 50


def _clean(text: str, cap: int = 200) -> str:
    t = html.unescape(re.sub(r"(?s)<[^>]+>", " ", text or ""))
    t = re.sub(r"\s+", " ", t).strip()
    try:
        from core.agent.injection import sanitize
        body, _sig = sanitize(t, "a news feed")
        t = body.split("\n", 1)[1] if "\n" in body else t
    except Exception:  # noqa: BLE001
        pass
    return t[:cap]


def _item_id(it: dict) -> str:
    key = it.get("id") or it.get("link") or it.get("title") or ""
    return hashlib.sha1(key.encode("utf-8", "replace"), usedforsecurity=False).hexdigest()[:16]  # an id, not security


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if isinstance(tag, str) else ""


def _parse_etree(xml: str) -> tuple[str, list[dict]]:
    # no entity declarations, ever (billion-laughs / XXE); defusedxml is used too when it is installed
    if re.search(r"<!ENTITY", xml, re.I):
        raise ValueError("feed declares XML entities")
    xml = re.sub(r"(?is)<!DOCTYPE[^>\[]*>", "", xml, count=1)
    try:
        import defusedxml.ElementTree as ET  # type: ignore
    except ImportError:
        import xml.etree.ElementTree as ET  # noqa: N814  (entities refused above)
    root = ET.fromstring(xml.strip().encode("utf-8"))
    title, items = "", []
    for el in root.iter():
        name = _local(el.tag)
        if name in ("channel", "feed") and not title:
            for ch in el:
                if _local(ch.tag) == "title":
                    title = "".join(ch.itertext())
                    break
        if name in ("item", "entry"):
            d = {"title": "", "link": "", "id": "", "published": "", "summary": ""}
            for ch in el:
                cn = _local(ch.tag)
                if cn == "title":
                    d["title"] = "".join(ch.itertext())
                elif cn == "link":
                    d["link"] = d["link"] or ch.get("href") or (ch.text or "").strip()
                elif cn in ("guid", "id"):
                    d["id"] = (ch.text or "").strip()
                elif cn in ("pubdate", "published", "updated", "date"):
                    d["published"] = d["published"] or (ch.text or "").strip()
                elif cn in ("description", "summary", "content"):
                    d["summary"] = d["summary"] or "".join(ch.itertext())
            items.append(d)
    if not title and _local(root.tag) not in ("rss", "feed", "rdf"):
        raise ValueError("not an RSS or Atom feed")
    return title, items


def _parse_feedparser(xml: str):
    import feedparser
    fp = feedparser.parse(xml.encode("utf-8"))           # bytes: feedparser must never treat the text as a URL to fetch
    if fp.get("bozo") and not fp.get("entries"):
        raise ValueError("not a feed")
    items = [{"title": e.get("title", ""), "link": e.get("link", ""), "id": e.get("id", ""),
              "published": e.get("published", "") or e.get("updated", ""), "summary": e.get("summary", "")}
             for e in fp.get("entries", [])]
    return (fp.get("feed") or {}).get("title", ""), items


def parse(xml: str) -> tuple[str, list[dict]]:
    """(feed title, items newest-first as given) with cleaned text."""
    try:
        title, items = _parse_feedparser(xml)
    except ImportError:
        title, items = _parse_etree(xml)
    out = []
    for it in items[:MAX_ITEMS]:
        link = it.get("link", "")
        out.append({"title": _clean(it.get("title", "")), "link": link if link.startswith(("http://", "https://")) else "",
                    "id": it.get("id", ""), "published": _clean(it.get("published", ""), 60),
                    "summary": _clean(it.get("summary", ""), 300)})
    return _clean(title, 120), [i for i in out if i["title"]]


def fetch_feed(url: str) -> tuple[str, list[dict]]:
    body, _ctype, _final = net.fetch(url, timeout=8, max_bytes=2_000_000)
    return parse(body)


def feeds() -> list[dict]:
    return STORE.load().get("feeds", [])


def add(url: str, fetcher=None) -> tuple[bool, str]:
    url = net.normalize_url(url)
    why = net.check_url(url)
    if why:
        return False, f"I can't add that feed: {why}."
    data = STORE.load()
    lst = data.setdefault("feeds", [])
    if any(f.get("url") == url for f in lst):
        return False, "That feed is already in your list."
    if len(lst) >= MAX_FEEDS:
        return False, f"You already have {MAX_FEEDS} feeds; remove one first."
    try:
        title, items = (fetcher or fetch_feed)(url)
    except Exception as e:  # noqa: BLE001
        return False, f"I couldn't read a feed at that link ({str(e)[:80]})."
    lst.append({"url": url, "title": title or net.site_name(url), "added": time.time(), "seen": []})
    STORE.save(data)
    return True, f"Added the feed {title or net.site_name(url)} with {len(items)} items."


def whats_new(limit: int = 8, fetcher=None) -> tuple[list[dict], list[str]]:
    """New items across all feeds (marked seen afterwards) and the names of feeds that failed."""
    data = STORE.load()
    new, failed = [], []
    for f in data.get("feeds", []):
        try:
            _title, items = (fetcher or fetch_feed)(f["url"])
        except Exception:  # noqa: BLE001
            failed.append(f.get("title") or f.get("url", ""))
            continue
        seen = set(f.get("seen", []))
        fresh = [dict(i, feed=f.get("title", "")) for i in items if _item_id(i) not in seen]
        new.extend(fresh)
        ids = [_item_id(i) for i in items]
        f["seen"] = (ids + [s for s in f.get("seen", []) if s not in set(ids)])[:MAX_SEEN]
    STORE.save(data)
    return new[:limit], failed
