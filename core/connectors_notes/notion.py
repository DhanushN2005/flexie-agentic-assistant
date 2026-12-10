"""Notion pages shared with an integration -> notes index (only pages whose last_edited_time changed are re-read).

Uses /v1/search for pages, /v1/blocks/{id}/children for their
text, the title taken from the property whose type is "title". Uses requests instead of httpx.
"""
from __future__ import annotations

import logging
import os

from core.connectors_notes import notes_index

logger = logging.getLogger("Flexie.Notion")
API = "https://api.notion.com/v1"
VERSION = "2022-06-28"
ENV = "NOTION_TOKEN"
MAX_PAGES = 300
MAX_BLOCK_PAGES = 5            # 5 x 100 blocks per Notion page
TIMEOUT = 15
SETUP_HELP = ("To search your Notion pages: open notion.so/my-integrations, create an internal integration, copy its secret, "
              "set it as the NOTION_TOKEN environment variable and restart Flexie. Then, in Notion, open each page you want "
              "searchable and use the ... menu, Connections, to add your integration. Finally say \"sync my notes\".")


def token() -> str:
    return (os.getenv(ENV) or "").strip()


def _headers(tok: str) -> dict:
    return {"Authorization": f"Bearer {tok}", "Notion-Version": VERSION, "Content-Type": "application/json"}


def _post(url: str, tok: str, body: dict) -> dict:
    import requests
    r = requests.post(url, headers=_headers(tok), json=body, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _get(url: str, tok: str, params: dict) -> dict:
    import requests
    r = requests.get(url, headers=_headers(tok), params=params, timeout=TIMEOUT)
    r.raise_for_status()
    return r.json()


def _rich(block_data: dict) -> str:
    return "".join(x.get("plain_text", "") for x in (block_data or {}).get("rich_text", []) if isinstance(x, dict))


def blocks_to_text(blocks: list[dict]) -> str:
    lines = []
    for b in blocks:
        t = b.get("type", "")
        data = b.get(t, {}) if isinstance(b.get(t), dict) else {}
        text = _rich(data)
        if not text:
            continue
        if t.startswith("heading_"):
            lines.append("#" * int(t[-1] if t[-1].isdigit() else 1) + " " + text)
        elif t in ("bulleted_list_item", "numbered_list_item"):
            lines.append("- " + text)
        elif t == "to_do":
            lines.append(("[x] " if data.get("checked") else "[ ] ") + text)
        else:
            lines.append(text)
    return "\n\n".join(lines)


def page_title(page: dict) -> str:
    for prop in (page.get("properties") or {}).values():
        if isinstance(prop, dict) and prop.get("type") == "title":
            t = "".join(x.get("plain_text", "") for x in prop.get("title", []) if isinstance(x, dict)).strip()
            if t:
                return t
    return "Untitled"


def _list_pages(tok: str) -> list[dict]:
    pages, cursor = [], None
    while len(pages) < MAX_PAGES:
        body = {"page_size": 100, "filter": {"property": "object", "value": "page"}}
        if cursor:
            body["start_cursor"] = cursor
        data = _post(f"{API}/search", tok, body)
        pages.extend(p for p in data.get("results", []) if isinstance(p, dict) and p.get("object") == "page")
        if not data.get("has_more") or not data.get("next_cursor"):
            break
        cursor = data["next_cursor"]
    return pages[:MAX_PAGES]


def _page_text(tok: str, page_id: str) -> str:
    blocks, cursor = [], None
    for _ in range(MAX_BLOCK_PAGES):
        params = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor
        data = _get(f"{API}/blocks/{page_id}/children", tok, params)
        blocks.extend(data.get("results", []))
        if not data.get("has_more") or not data.get("next_cursor"):
            break
        cursor = data["next_cursor"]
    return blocks_to_text(blocks)


def sync(tok: str | None = None) -> dict:
    """Returns {"added", "updated", "removed", "unchanged", "error"}; error "not_configured" without a token."""
    tok = tok if tok is not None else token()
    res = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "error": ""}
    if not tok:
        res["error"] = "not_configured"
        return res
    try:
        pages = _list_pages(tok)
    except Exception as e:  # noqa: BLE001
        res["error"] = f"Notion did not answer ({type(e).__name__})"
        return res
    state = notes_index.STATE.load()
    known: dict = state.setdefault("notion", {})
    seen = set()
    for p in pages:
        pid = str(p.get("id", ""))
        if not pid or p.get("archived") or p.get("in_trash"):
            continue
        seen.add(pid)
        edited = str(p.get("last_edited_time", ""))
        prev = known.get(pid)
        if prev and prev.get("edited") == edited:
            res["unchanged"] += 1
            continue
        try:
            text = _page_text(tok, pid)
        except Exception as e:  # noqa: BLE001
            logger.debug("[notion] page %s unreadable: %s", pid, e)
            continue
        title = page_title(p)
        n = notes_index.replace_doc(f"notion:{pid}", title, text, (prev or {}).get("chunks", 0))
        known[pid] = {"edited": edited, "chunks": n, "title": title}
        res["updated" if prev else "added"] += 1
    if len(pages) < MAX_PAGES:                     # only prune when we saw the full list
        for pid in [x for x in known if x not in seen]:
            notes_index.drop_doc(f"notion:{pid}", known[pid].get("chunks", 0))
            del known[pid]
            res["removed"] += 1
    notes_index.STATE.save(state)
    return res
