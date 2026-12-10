"""Notes connectors: Obsidian vault + Notion pages synced into a keyword index, and RSS feeds.

Phrases:
  "sync my notes" / "sync my obsidian vault" / "sync notion"       -> notes_sync
  "search my notes for X" / "search my obsidian notes for X"      -> notes_search (top 3 snippets with note names)
  "add feed <url>" / "subscribe to the feed <url>"                -> feed_add
  "list feeds" / "list my feeds"                                  -> feed_list
  "what's new in my feeds" / "check my feeds"                     -> feed_news

Sources: Obsidian, Notion and RSS. All indexed and fetched text is
untrusted third-party data: it is scrubbed by the keyword index (the memory scrubber), defused with
core.agent.injection.sanitize before it is shown, and never executed or followed.
"""
from __future__ import annotations

import logging
import re
import threading

from core.connectors_notes import net, notes_index, notion, obsidian, rss
from core.feature_registry import on_startup, register

logger = logging.getLogger("Flexie.Notes")

SYNC_EVERY_S = 30 * 60
_sync_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()

_LEAD = r"^(?:(?:hey|ok|okay|please|flexie|can you|could you|would you|will you)[\s,]+)*"
_SRC = r"(?:obsidian\s+|notion\s+)?"

SYNC_PATTERNS = [
    (_LEAD + r"(?:sync|resync|re-sync|refresh|re-?index|index|update)\s+(?:all\s+)?(?:of\s+)?my\s+" + _SRC + r"(?:notes|vault|notion(?:\s+pages)?)\b", 0.97),
    (_LEAD + r"(?:sync|resync|refresh|re-?index)\s+(?:my\s+|the\s+)?(?:obsidian(?:\s+vault)?|notion(?:\s+pages)?)\b", 0.97),
]
SEARCH_PATTERNS = [
    (_LEAD + r"(?:search|look|check)\s+(?:in\s+|through\s+)?my\s+" + _SRC + r"(?:notes|vault|notion(?:\s+pages)?)\s+(?:for|about)\s+\S", 0.97),
    (_LEAD + r"(?:search|find)\s+(?:for\s+)?.{2,80}?\s+in\s+my\s+" + _SRC + r"(?:notes|vault|notion(?:\s+pages)?)\s*\??$", 0.96),
]
FEED_ADD_PATTERNS = [
    (_LEAD + r"(?:add|subscribe\s+to|follow)\s+(?:the\s+|this\s+|a\s+|an\s+)?(?:rss\s+|atom\s+|news\s+)?feed\s+(?:at\s+)?(?:https?://|www\.)\S+", 0.97),
    (_LEAD + r"add\s+(?:https?://|www\.)\S+\s+(?:to\s+)?(?:as\s+)?(?:a\s+|my\s+)?(?:rss\s+)?feeds?\b", 0.97),
]
FEED_LIST_PATTERNS = [
    (_LEAD + r"(?:list|show|what\s+are)\s+(?:me\s+)?(?:all\s+)?(?:of\s+)?(?:my\s+)?(?:rss\s+|news\s+)?feeds\s*\??$", 0.97),
]
FEED_NEWS_PATTERNS = [
    (_LEAD + r"(?:what(?:'s|\s+is)\s+new|anything\s+new)\s+(?:in|on|from)\s+my\s+(?:rss\s+|news\s+)?feeds\b", 0.97),
    (_LEAD + r"(?:check|read|refresh)\s+my\s+(?:rss\s+|news\s+)?feeds\b", 0.97),
]


# ---------------------------------------------------------------------------------------------------------------- sync
def sync_all(quiet: bool = True) -> dict:
    """Sync every configured source. {"obsidian": result or None, "notion": result or None}."""
    with _sync_lock:
        out = {"obsidian": None, "notion": None}
        if obsidian.vault_path():
            try:
                out["obsidian"] = obsidian.sync()
            except Exception as e:  # noqa: BLE001
                out["obsidian"] = {"error": str(e)[:120]}
        if notion.token():
            try:
                out["notion"] = notion.sync()
            except Exception as e:  # noqa: BLE001
                out["notion"] = {"error": str(e)[:120]}
        return out


def _describe(name: str, r: dict) -> str:
    if r.get("error"):
        return f"{name}: {r['error']}."
    changed = r.get("added", 0) + r.get("updated", 0)
    bits = [f"{changed} new or changed note{'s' if changed != 1 else ''}"]
    if r.get("removed"):
        bits.append(f"{r['removed']} removed")
    bits.append(f"{r.get('unchanged', 0)} unchanged")
    return f"{name}: " + ", ".join(bits) + "."


def handle_sync(orch, command: str) -> bool:
    low = command.lower()
    want_notion = "notion" in low
    want_obsidian = "obsidian" in low or "vault" in low
    if not want_notion and not want_obsidian:
        want_notion = want_obsidian = True
    parts = []
    with _sync_lock:
        if want_obsidian:
            if obsidian.vault_path():
                parts.append(_describe("Obsidian", obsidian.sync()))
            elif not want_notion or not notion.token():
                parts.append(obsidian.SETUP_HELP)
        if want_notion:
            if notion.token():
                parts.append(_describe("Notion", notion.sync()))
            elif not want_obsidian or not obsidian.vault_path():
                parts.append(notion.SETUP_HELP if "notion" in low else
                             "Notion is not connected (set NOTION_TOKEN to add it).")
    orch.speak(" ".join(parts) or "Nothing to sync.")
    return True


# ---------------------------------------------------------------------------------------------------------------- search
def parse_query(command: str) -> str:
    t = " ".join((command or "").split())
    m = re.search(r"\bmy\s+" + _SRC + r"(?:notes|vault|notion(?:\s+pages)?)\s+(?:for|about)\s+(.+)$", t, re.I)
    if m:
        return m.group(1).strip(" ?.!")
    m = re.search(r"(?:search|find)\s+(?:for\s+)?(.+?)\s+in\s+my\s+" + _SRC + r"(?:notes|vault|notion(?:\s+pages)?)", t, re.I)
    return m.group(1).strip(" ?.!") if m else ""


def _safe(text: str) -> str:
    try:
        from core.agent.injection import sanitize
        body, _sig = sanitize(text, "your notes")
        return body.split("\n", 1)[1] if "\n" in body else text
    except Exception:  # noqa: BLE001
        return text


def handle_search(orch, command: str) -> bool:
    q = parse_query(command)
    if not q:
        orch.speak("What should I look for in your notes?")
        return True
    hits = notes_index.search(q, limit=3)
    if not hits:
        if not obsidian.vault_path() and not notion.token():
            orch.speak("I don't have any notes to search yet. " + obsidian.SETUP_HELP)
        else:
            orch.speak(f"I found nothing about {q} in your notes. If you added notes recently, say: sync my notes.")
        return True
    spoken = [f"In {h['name']}: {_safe(h['snippet'])}" for h in hits]
    try:
        orch.send_to_ui("SAY", f"### Notes matching \"{q}\"\n\n" + "\n\n".join(
            f"**{h['name']}** ({h['source'].split(':', 1)[0]})\n> {_safe(h['snippet'])}" for h in hits))
    except Exception:  # noqa: BLE001
        pass
    orch.speak(f"Top {len(hits)} from your notes. " + " ".join(spoken))
    ctx = getattr(orch, "ctx", None)
    if ctx is not None and hasattr(ctx, "update"):
        try:
            ctx.update(last_response=" ".join(spoken), current_topic=q)
        except Exception:  # noqa: BLE001
            pass
    return True


# ---------------------------------------------------------------------------------------------------------------- feeds
def handle_feed_add(orch, command: str) -> bool:
    url = net.find_url(command)
    if not url:
        orch.speak("Which feed? Give me its full web address.")
        return True
    _ok, msg = rss.add(url)
    orch.speak(msg)
    return True


def handle_feed_list(orch, command: str) -> bool:
    fs = rss.feeds()
    if not fs:
        orch.speak("You have no feeds yet. Say: add feed followed by the feed's web address.")
        return True
    try:
        orch.send_to_ui("SAY", "### Feeds\n\n" + "\n".join(f"{i}. {f.get('title') or f['url']} <{f['url']}>" for i, f in enumerate(fs, 1)))
    except Exception:  # noqa: BLE001
        pass
    names = ", ".join((f.get("title") or net.site_name(f["url"])) for f in fs[:8])
    orch.speak(f"You follow {len(fs)} feed{'s' if len(fs) != 1 else ''}: {names}" + (" and more." if len(fs) > 8 else "."))
    return True


def handle_feed_news(orch, command: str) -> bool:
    if not rss.feeds():
        orch.speak("You have no feeds yet. Say: add feed followed by the feed's web address.")
        return True
    try:
        orch.send_to_ui("STATE", "PROCESSING")
    except Exception:  # noqa: BLE001
        pass
    items, failed = rss.whats_new(limit=8)
    fail = f" I couldn't reach {', '.join(failed[:3])}." if failed else ""
    if not items:
        orch.speak("Nothing new in your feeds since I last checked." + fail)
        return True
    try:
        orch.send_to_ui("SAY", "### New in your feeds\n\n" + "\n".join(
            f"- **{i['feed']}**: {i['title']}" + (f" <{i['link']}>" if i["link"] else "") for i in items))
    except Exception:  # noqa: BLE001
        pass
    spoken = "; ".join(f"{i['feed']}: {i['title']}" for i in items[:5])
    orch.speak(f"{len(items)} new item{'s' if len(items) != 1 else ''}. {spoken}." + fail)
    return True


# ---------------------------------------------------------------------------------------------------------------- startup
def _loop() -> None:
    while True:
        try:
            sync_all()
        except Exception as e:  # noqa: BLE001
            logger.warning("[notes] background sync failed: %s", e)
        if _stop.wait(SYNC_EVERY_S):
            return


def start(_orch) -> None:
    """on_startup hook: a daemon thread that syncs Obsidian/Notion now and every 30 minutes (only when configured)."""
    global _thread
    if not obsidian.vault_path() and not notion.token():
        return
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, name="flexie-notes-sync", daemon=True)
    _thread.start()


register("notes_sync", handle_sync, patterns=SYNC_PATTERNS,
         summary="sync the user's Obsidian vault and Notion pages into the notes search index", effect="write", online=True,
         example="sync my notes")
register("notes_search", handle_search, patterns=SEARCH_PATTERNS,
         summary="search the user's synced Obsidian/Notion notes and read the top 3 snippets with note names", effect="read",
         example="search my notes for the trip budget")
register("feed_add", handle_feed_add, patterns=FEED_ADD_PATTERNS, summary="add an RSS or Atom feed to follow", effect="write",
         online=True, example="add feed https://hnrss.org/frontpage")
register("feed_list", handle_feed_list, patterns=FEED_LIST_PATTERNS, summary="list the RSS feeds the user follows", effect="read",
         example="list my feeds")
register("feed_news", handle_feed_news, patterns=FEED_NEWS_PATTERNS, summary="read the new items in the user's RSS feeds",
         effect="read", online=True, example="what's new in my feeds")
on_startup("notes_sync", start)
