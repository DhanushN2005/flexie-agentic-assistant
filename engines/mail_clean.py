"""Turn a raw email body into what a person would actually read.

Summaries used to be built from the first 300 characters of the raw text, which for real mail is header lines,
dates, postal addresses and PIN codes, so the assistant described the wrapper instead of the message.

``clean_email_text`` removes, in order: HTML markup, quoted replies, signatures, marketing/legal footers,
postal-address and registration blocks, tracking and image placeholders, and bare URLs. It keeps the sentences,
dates, amounts and names that are part of the message itself. Pure functions, no I/O.
"""
from __future__ import annotations

import html
import re
from html.parser import HTMLParser

_BLOCK_TAGS = {"p", "div", "br", "tr", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section",
               "article", "header", "footer", "blockquote", "hr"}
_SKIP_TAGS = {"script", "style", "head", "title", "noscript"}


class _TextExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0
        self._quote = 0

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag == "blockquote":
            self._quote += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")
        if tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS:
            self._skip = max(0, self._skip - 1)
        elif tag == "blockquote":
            self._quote = max(0, self._quote - 1)
            self.parts.append("\n")
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip and not self._quote:     # quoted replies are dropped at the source
            self.parts.append(data)


def html_to_text(markup: str) -> str:
    """Plain text of an HTML mail. Tolerates broken markup; never raises."""
    try:
        parser = _TextExtractor()
        parser.feed(markup or "")
        parser.close()
        return "".join(parser.parts)
    except Exception:  # noqa: BLE001
        return re.sub(r"<[^>]+>", " ", html.unescape(markup or ""))


_LOOKS_HTML = re.compile(r"<\s*(?:html|body|div|table|p|br|span|a)\b", re.I)

# a reply header such as "On Tue, 3 Mar 2026 at 10:00, Name <a@b.com> wrote:"  (may wrap onto 2 lines)
_QUOTE_START = [
    re.compile(r"^\s*On\s.{5,200}\bwrote:\s*$", re.I),
    re.compile(r"^\s*-{2,}\s*(?:original message|forwarded message)\s*-{2,}\s*$", re.I),
    re.compile(r"^\s*_{5,}\s*$"),
    re.compile(r"^\s*From:\s.+$", re.I),             # only counts when a Sent:/Date: line follows (checked below)
    re.compile(r"^\s*Le\s.{5,200}\sa\s+écrit\s*:\s*$", re.I),
]
_SIGNATURE = [
    re.compile(r"^\s*--\s*$"),
    re.compile(r"^\s*(?:sent from my (?:iphone|ipad|android|mobile|phone|galaxy)|get outlook for (?:ios|android)|"
               r"sent from outlook|sent from yahoo mail|sent via)\b", re.I),
    re.compile(r"^\s*(?:regards|best regards|warm regards|kind regards|thanks and regards|thanks & regards|"
               r"with regards|sincerely|cheers)\s*[,.]?\s*$", re.I),
]
_FOOTER = re.compile(
    r"unsubscribe|manage (?:your )?(?:email )?(?:preferences|subscription)|view (?:this )?(?:email )?in (?:your )?browser|"
    r"you(?:'re| are) receiving this (?:email|message)|this (?:e-?mail|message) (?:was sent|is intended|and any)|"
    r"all rights reserved|privacy policy|terms (?:of use|and conditions|& conditions)|do not reply to this|"
    r"this is an? (?:auto-?generated|system[- ]generated|automated)|please do not share|confidentiality notice|"
    r"disclaimer\b|copyright\s*(?:©|\(c\))|©\s*\d{4}|click here to|powered by", re.I)
_ADDRESS_WORDS = re.compile(
    r"\b(?:road|rd\.?|street|st\.|nagar|layout|sector|floor|tower|plaza|block|colony|avenue|ave\.?|lane|village|"
    r"district|taluk|marg|chowk|cross|main|phase|india|bangalore|bengaluru|mumbai|delhi|chennai|hyderabad|kolkata|pune)\b",
    re.I)
_REGISTRATION = re.compile(
    r"\b(?:pin\s*code|pincode|postal code|zip code|registered office|regd\.? office|corporate office|head office|"
    r"CIN\s*[:#]|GSTIN|GST No|PAN\s*[:#]|IRDAI|SEBI reg|RBI reg|reg\.? no)\b", re.I)
_PIN = re.compile(r"(?<!\d)\d{6}(?!\d)")
_HEADERISH = re.compile(r"^\s*(?:date|sent|from|to|cc|bcc|subject|reply-to|message-id)\s*:", re.I)
_URL_ONLY = re.compile(r"^\s*(?:<\s*)?(?:https?://|www\.)\S+(?:\s*>)?\s*$", re.I)
_PLACEHOLDER = re.compile(r"^\s*(?:\[(?:image|cid|logo|banner|icon)[^\]]*\]|\[\s*\]|<\s*image[^>]*>)\s*$", re.I)
_INVISIBLE = re.compile("[​‌‍⁠﻿­͏]")
_NOISE_LINE = re.compile(r"^[\s\W_]{1,6}$")


def _strip_quoted(lines: list[str]) -> list[str]:
    out: list[str] = []
    for i, line in enumerate(lines):
        if line.lstrip().startswith(">"):
            continue
        hit = any(p.match(line) for p in _QUOTE_START[:3] + _QUOTE_START[4:])
        if not hit and _QUOTE_START[3].match(line):                      # "From:" starts a quoted header block only
            window = " ".join(lines[i + 1:i + 5])                        # when Sent:/Date:/To:/Subject: follows it
            hit = bool(re.search(r"\b(?:sent|date|to|subject)\s*:", window, re.I))
        if not hit and re.match(r"^\s*On\s.{3,120}$", line, re.I) and i + 1 < len(lines) and re.search(
                r"\bwrote:\s*$", lines[i + 1], re.I):
            hit = True                                                   # "On ... \n ... wrote:" wrapped
        if hit and out:                                                  # never drop a mail that is ONLY quote
            break
        out.append(line)
    return out


def _strip_signature(lines: list[str]) -> list[str]:
    n = len(lines)
    for i, line in enumerate(lines):
        if i < max(2, n // 5):                                           # a sign-off cannot be the opening lines
            continue
        if any(p.match(line) for p in _SIGNATURE):
            return lines[:i]
    return lines


def _strip_footer(lines: list[str]) -> list[str]:
    n = len(lines)
    cut = None
    for i, line in enumerate(lines):
        if _FOOTER.search(line) and i >= int(n * 0.45):                  # boilerplate lives at the bottom
            cut = i
            break
    kept = lines[:cut] if cut is not None else lines
    return [ln for ln in kept if not (_FOOTER.search(ln) and len(ln) < 160)]


def _is_address_line(line: str) -> bool:
    if _REGISTRATION.search(line):
        return True
    return bool(_PIN.search(line) and _ADDRESS_WORDS.search(line))


def clean_email_text(raw: str, max_chars: int = 4000) -> str:
    """The readable message in ``raw`` (plain text or HTML). Returns '' when nothing readable is left."""
    text = raw or ""
    if _LOOKS_HTML.search(text):
        text = html_to_text(text)
    text = _INVISIBLE.sub("", text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " "))
    lines = [ln.rstrip() for ln in text.split("\n")]

    lines = _strip_quoted(lines)
    lines = _strip_signature(lines)
    lines = _strip_footer(lines)

    cleaned: list[str] = []
    started = False
    for ln in lines:
        s = ln.strip()
        if not s:
            if cleaned and cleaned[-1] != "":
                cleaned.append("")
            continue
        if _URL_ONLY.match(s) or _PLACEHOLDER.match(s) or _NOISE_LINE.match(s):
            continue
        if _is_address_line(s):
            continue
        if not started and _HEADERISH.match(s):                          # header lines pasted at the top of the body
            continue
        started = True
        s = re.sub(r"\[(?:image|cid):[^\]]*\]", "", s, flags=re.I)
        s = re.sub(r"<(?:https?://|mailto:)[^>]+>", "", s)              # "<https://...>" link tails
        s = re.sub(r"\s{2,}", " ", s).strip()
        if s:
            cleaned.append(s)
    while cleaned and cleaned[-1] == "":
        cleaned.pop()
    out = "\n".join(cleaned).strip()
    if len(out) > max_chars:
        out = out[:max_chars].rsplit(" ", 1)[0] + " ..."
    return out


def email_text(message: dict, max_chars: int = 4000) -> str:
    """Readable text of a message dict from ``EmailEngine`` (uses the cached cleaned copy when present)."""
    if not isinstance(message, dict):
        return ""
    cached = message.get("clean")
    if isinstance(cached, str) and cached:
        return cached[:max_chars]
    return clean_email_text(message.get("body") or message.get("preview") or "", max_chars=max_chars)
