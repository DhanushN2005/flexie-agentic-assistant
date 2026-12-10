"""Money amounts in text: find them, turn them into numbers, and pick the one that belongs to a product.

Used by deep research (to make sure an answer never quotes a price no page stated) and by price monitors.
"""
from __future__ import annotations

import re

_CUR = r"(?:₹|rs\.?|inr|\$|usd|us\$|€|eur|£|gbp)"
PRICE_RX = re.compile(
    rf"(?:{_CUR}\s?\d[\d,]*(?:\.\d+)?(?:\s?(?:k|lakhs?|lacs?)\b)?"
    rf"|\b\d[\d,]*(?:\.\d+)?\s?(?:k\s)?(?:rupees|rs\.?|inr|usd|dollars|euros?)(?![a-z]))",
    re.I)
_STOP = set("the a an and or of for to in on at by with from is are price prices cost buy new best online india".split())


def value_of(raw: str) -> float | None:
    s = (raw or "").lower()
    num = re.search(r"\d[\d,]*(?:\.\d+)?", s)
    if not num:
        return None
    try:
        v = float(num.group(0).replace(",", ""))
    except ValueError:
        return None
    if re.search(r"\d\s?k\b", s):
        v *= 1000
    elif re.search(r"lakhs?|lacs?", s):
        v *= 100000
    return round(v, 2)


def find_prices(text: str) -> list[tuple[float, int, str]]:
    """[(value, position, raw text)] in reading order."""
    out = []
    for m in PRICE_RX.finditer(text or ""):
        v = value_of(m.group(0))
        if v is not None and v > 0:
            out.append((v, m.start(), m.group(0).strip()))
    return out


def price_values(text: str) -> set[float]:
    return {v for v, _p, _r in find_prices(text)}


def parse_amount(text: str) -> float | None:
    """A budget or threshold the user said: '25k', '₹25,000', '1.5 lakh', '$300', '40000 rupees', '25 thousand'."""
    m = re.search(r"(?:₹|rs\.?|inr|\$|usd|€|£)?\s*(\d[\d,]*(?:\.\d+)?)\s*(k\b|thousand|lakhs?|lacs?|crores?)?", text or "", re.I)
    if not m:
        return None
    v = float(m.group(1).replace(",", ""))
    unit = (m.group(2) or "").lower()
    if unit in ("k", "thousand"):
        v *= 1000
    elif unit.startswith(("lakh", "lac")):
        v *= 100000
    elif unit.startswith("crore"):
        v *= 10000000
    return round(v, 2)


def currency_of(text: str) -> str:
    t = (text or "").lower()
    if "$" in t or "usd" in t or "dollar" in t:
        return "$"
    if "€" in t or "eur" in t:
        return "€"
    if "£" in t or "gbp" in t:
        return "£"
    return "₹"


def _keys(product: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]{2,}", (product or "").lower()) if w not in _STOP]


def extract_price(text: str, product: str = "", window: int = 250) -> tuple[float, str] | None:
    """The price that most likely belongs to ``product`` on a page, or None.

    With a product name: only amounts within ``window`` characters of a place where the name's words appear.
    Among the candidates an amount right after "price" / "offer" / "deal" / "now" / "only" wins, else the first one.
    """
    prices = find_prices(text)
    if not prices:
        return None
    low = (text or "").lower()
    keys = _keys(product)
    if keys:
        need = max(1, (len(keys) + 1) // 2)          # at least half of the product's words near the amount
        cands = []
        for v, pos, raw in prices:
            segment = low[max(0, pos - window): pos + window]
            near = {k for k in keys if re.search(r"\b" + re.escape(k), segment)}
            if len(near) >= need:
                cands.append((v, pos, raw))
        if not cands:
            return None
        prices = cands
    for v, pos, raw in prices:
        if re.search(r"\b(?:price|offer|deal|now|only|sale|special)\b[^\d]{0,25}$", low[max(0, pos - 40):pos]):
            return v, raw
    v, _pos, raw = prices[0]
    return v, raw
