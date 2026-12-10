"""Mask credentials in text before it leaves the machine (cloud prompts) or reaches a log line.

Reuses the key-shape / bearer / labelled
patterns of ``core.memory_manager.scrub`` (one definition of "what an API key looks like") and adds what a PROMPT
needs on top: passwords inside URLs, AWS secret keys, and long hex / base64 secrets that sit next to a word such as
key, token, secret or password.

Unlike ``scrub`` it does NOT mask free-floating long hex / base64 runs (git hashes, file ids, code identifiers are
normal prompt content) and it does not touch OTP / PIN phrases (asking a model "what is a PIN" must still work).
"""
from __future__ import annotations

import re

from core.memory_manager import _BEARER, _KEY_SHAPES, _LABELLED, _TOKEN_LABELLED, REDACTED

_QUICK = re.compile(r"(?i)sk-|gsk_|gh[pousr]_|github_pat_|xox|glpat-|hf_|AIza|AKIA|ASIA|SG\.|_live_|bearer|pass|pwd|"
                    r"secret|key|credential|token|auth|://[^/\s]*@")
_URL_PASSWORD = re.compile(r"(?i)\b([a-z][a-z0-9+.\-]*://[^\s:/@]+:)([^\s@/]+)(@)")
_AWS_SECRET = re.compile(r"(?i)\b(aws[_ -]?secret[_ -]?(?:access[_ -]?)?key\b[\"']?\s*[:=]?\s*[\"']?)([A-Za-z0-9/+=]{40})\b")
_NEAR_WORD = re.compile(
    r"(?i)\b(?:api[_ -]?key|apikey|key|token|secret|password|passwd|pwd|credential|auth|signature|client[_ -]?secret)s?\b"
    r"([^\n]{0,30}?)(?<![A-Za-z0-9+/_\-])([A-Fa-f0-9]{24,}|[A-Za-z0-9+/_\-]{24,}={0,2})(?![A-Za-z0-9+/_\-])")


def _secretish(tok: str) -> bool:
    """A long run is a secret when it is hex, or mixes letters and digits (words and paths are not)."""
    if re.fullmatch(r"[A-Fa-f0-9]{24,}", tok):
        return True
    digits = sum(c.isdigit() for c in tok)
    letters = sum(c.isalpha() for c in tok)
    return digits >= 3 and letters >= 3


def strip(text):
    """Return ``text`` with credentials replaced by ``[REDACTED]``. Non-strings are returned unchanged; never raises."""
    if not isinstance(text, str) or len(text) < 6:
        return text
    try:
        if _QUICK.search(text) is None:
            return text
        out = _KEY_SHAPES.sub(REDACTED, text)
        out = _BEARER.sub("Bearer " + REDACTED, out)
        out = _URL_PASSWORD.sub(lambda m: m.group(1) + REDACTED + m.group(3), out)
        out = _AWS_SECRET.sub(lambda m: m.group(1) + REDACTED, out)
        out = _LABELLED.sub(lambda m: m.group(1) + m.group(2) + REDACTED, out)
        out = _TOKEN_LABELLED.sub(lambda m: m.group(1) + m.group(2) + REDACTED, out)
        out = _NEAR_WORD.sub(lambda m: m.group(0)[: m.start(2) - m.start(0)] + REDACTED
                             if _secretish(m.group(2)) else m.group(0), out)
        return out
    except Exception:  # noqa: BLE001  (a stripper bug must never break a model call)
        return text


def strip_messages(messages):
    """Copy of an OpenAI-style message list with every ``content`` string stripped."""
    out = []
    for m in messages or []:
        if isinstance(m, dict) and isinstance(m.get("content"), str):
            m = {**m, "content": strip(m["content"])}
        out.append(m)
    return out


__all__ = ["strip", "strip_messages"]
