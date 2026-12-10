"""Web search that keeps the result URLs (the existing core.handlers.research._web_search returns only titles and
snippets). Uses ddgs when installed (as core.brain does), else the same DuckDuckGo HTML page research.py scrapes.
Never falls back to the language model: a research answer must come from real pages."""
from __future__ import annotations

import logging
import urllib.parse

logger = logging.getLogger("Flexie.WebSearch")


def _ddgs(query: str, n: int) -> list[dict]:
    try:
        from ddgs import DDGS
    except Exception:  # noqa: BLE001
        return []
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with DDGS() as d:
            rows = list(d.text(query, max_results=n, safesearch="moderate", timeout=8) or [])
    return [{"title": r.get("title", ""), "url": r.get("href") or r.get("url") or "", "snippet": r.get("body", "")}
            for r in rows if isinstance(r, dict)]


def _unwrap(href: str) -> str:
    if href.startswith("//"):
        href = "https:" + href
    p = urllib.parse.urlparse(href)
    if "duckduckgo.com" in (p.hostname or "") and p.path.startswith("/l/"):
        q = urllib.parse.parse_qs(p.query).get("uddg")
        if q:
            return q[0]
    return href


def _ddg_html(query: str, n: int) -> list[dict]:
    import requests
    from bs4 import BeautifulSoup
    r = requests.get("https://html.duckduckgo.com/html/?q=" + urllib.parse.quote_plus(query),
                     headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}, timeout=8)
    soup = BeautifulSoup(r.text, "html.parser")
    out = []
    for res in soup.select(".result")[: n * 2]:
        a = res.select_one(".result__a")
        sn = res.select_one(".result__snippet")
        if not a or not a.get("href"):
            continue
        out.append({"title": a.get_text(strip=True), "url": _unwrap(a["href"]), "snippet": sn.get_text(strip=True) if sn else ""})
    return out[:n]


BACKENDS = [_ddgs, _ddg_html]


def search(query: str, n: int = 5) -> list[dict]:
    """[{"title", "url", "snippet"}] best first; [] when every backend fails."""
    for backend in BACKENDS:
        try:
            rows = [r for r in backend(query, n) if r.get("url", "").startswith(("http://", "https://"))]
            if rows:
                return rows[:n]
        except Exception as e:  # noqa: BLE001
            logger.debug("[websearch] %s failed: %s", getattr(backend, "__name__", backend), e)
    return []
