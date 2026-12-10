import logging
import re
import urllib.parse
import webbrowser

from utils.helpers import open_url_in_chrome

_BROWSER_NAMES = ("chrome", "edge", "firefox", "browser", "opera", "brave")

_IN_BROWSER_PATTERNS = [
    r"\bin\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\b",
    r"\bon\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\b",
    r"\busing\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\b",
    r"\bwith\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\b",
    r"\bbrowser automation\b",
    r"\busing playwright\b",
]


def _wants_browser_search(c: str, orch) -> bool:
    """True when the command explicitly targets an open browser or context shows one is active."""
    cl = c.lower()
    if any(re.search(p, cl) for p in _IN_BROWSER_PATTERNS):
        return True
    # Situation-aware: browser was opened earlier this session
    ctx = getattr(orch, "ctx", None)
    if ctx and getattr(ctx, "browser_open", False):
        return True
    return False


def handle_search(orch, c):
    cl = c.lower()

    # 1. Strip "in the opened chrome/browser/edge" phrasing from the raw command first
    clean_query = re.sub(
        r"\bin\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\s*",
        "", cl
    ).strip()
    clean_query = re.sub(
        r"\b(?:on|using|with)\s+(?:the\s+)?(?:open(?:ed)?\s+)?(?:chrome|edge|firefox|browser|opera|brave)\b",
        "", clean_query
    ).strip()

    # 2. Strip leading trigger words
    clean_query = re.sub(
        r"^(?:(?:search on chrome for|search on chrome|search for|search|google|look up|go to|find|check out|check)\s+)+",
        "", clean_query
    ).strip()

    # 3. Also strip remaining trailing browser/platform words
    clean_query = re.sub(
        r"\b(in chrome|on chrome|with chrome|in browser|using browser|on edge|in edge)\b",
        "", clean_query
    ).strip()

    if not clean_query and any(b in cl for b in _BROWSER_NAMES):
        orch.speak("Opening your Google Chrome.")
        try:
            open_url_in_chrome('https://www.google.com')
        except Exception as _e:
            logging.debug("[core/handlers/search.py] Swallowed exception: %s: %s", type(_e).__name__, _e)
            webbrowser.open("https://www.google.com")
        return True

    try:
        from core.search_query import build as _build_query
        clean_query = _build_query(orch, c) or clean_query          # a real query, not the spoken sentence (uses the conversation)
    except Exception as _e:  # noqa: BLE001
        logging.debug("[search] query rewrite skipped: %s", _e)

    if clean_query:
        orch.send_to_ui("STATE", "PROCESSING")
        use_browser = _wants_browser_search(c, orch)

        if use_browser:
            # Fast path: speak immediately, open Google — no LLM call needed
            orch.speak(f"Searching for {clean_query} in Chrome.")
            orch.ctx.update(query=clean_query, last_search=clean_query)
            url = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_query)}"
            # Try Playwright first (keeps same tab), fall back to OS launch
            if hasattr(orch, "browser") and orch.browser:
                try:
                    orch.browser.navigate(url)
                    return True
                except Exception as _be:
                    logging.debug("BrowserEngine navigate failed, using OS: %s", _be)
            try:
                open_url_in_chrome(url)
            except Exception as _e:
                logging.debug("[core/handlers/search.py] OS launch error: %s", _e)
                webbrowser.open(url)
            return True

        # Knowledge search: ask the brain, then open a browser tab
        try:
            summary = orch.brain.ask(
                f"Query: {clean_query}. Give a concise Answer/Summary in 2-3 sentences for a voice assistant.",
                max_tokens=200,
            )
        except Exception as _e:  # noqa: BLE001
            logging.debug("[search] knowledge answer failed: %s: %s", type(_e).__name__, _e)
            summary = None
        if not summary or not str(summary).strip():
            summary = f"I couldn't get an answer for {clean_query} right now, so I'm opening the search results instead."
        else:
            orch.ctx.update(query=clean_query, last_response=summary)
        orch.speak(summary)

        url = f"https://www.google.com/search?q={urllib.parse.quote_plus(clean_query)}"
        try:
            open_url_in_chrome(url)
        except Exception as _e:
            logging.debug("[core/handlers/search.py] Swallowed exception: %s: %s", type(_e).__name__, _e)
            webbrowser.open(url)
    else:
        orch.speak("What should I search for?")
    return True
