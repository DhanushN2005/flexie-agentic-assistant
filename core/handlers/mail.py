"""
Mail handler — routes all email/mail intents to EmailEngine.

Supported intents (also registered in dispatcher.py):
  mail_check      — list unread inbox
  mail_read       — read a specific email (by number or sender)
  mail_send       — compose + send (AI-assisted or direct)
  mail_reply      — reply to email (AI-drafted or typed)
  mail_forward    — forward an email to another address
  mail_search     — search inbox by keyword
  mail_delete     — delete an email
  mail_archive    — archive an email
  mail_mark_read  — mark as read
  mail_draft      — save as draft
  mail_count      — how many unread emails
  mail_sent       — show sent emails
  mail_folders    — list available folders
  mail_summarize  — AI-powered inbox summary
  mail_compose    — AI-compose a new email
  gmail           — backward-compat alias for mail_check
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

log = logging.getLogger("Flexie.MailHandler")


# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _email(orch):
    """Return the EmailEngine, or raise a clear error."""
    e = getattr(orch, "email", None)
    if e is None:
        raise AttributeError("EmailEngine not wired to orchestrator (orch.email is None).")
    return e


def _readable(message) -> str:
    """The message text a person would read: quotes, signatures, footers and address blocks removed."""
    from engines.mail_clean import email_text
    return email_text(message)


def _brain(orch):
    return getattr(orch, "brain", None)


_ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "sixth": 6, "seventh": 7, "eighth": 8,
             "ninth": 9, "tenth": 10}


def _extract_number(text: str) -> int | None:
    """The email's position, only when the words point at an email ('read email 2', 'the 2nd mail', 'number 3').

    A number inside the message itself ('reply saying I'll be there in 10 minutes') is never an index.
    """
    t = (text or "").lower()
    m = (re.search(r"\b(?:e-?mail|mail|message|number|no\.?|#)\s*(\d+)\b", t)
         or re.search(r"\b(\d+)(?:st|nd|rd|th)?\s+(?:e-?mail|mail|message|one)\b", t))
    if m:
        return int(m.group(1))
    m = re.search(r"\b(" + "|".join(_ORDINALS) + r")\s+(?:e-?mail|mail|message|one)\b", t)
    if m:
        return _ORDINALS[m.group(1)]
    if len(t.split()) <= 3:                       # "read 2", "open 3"
        m = re.search(r"\b(\d+)\b", t)
        return int(m.group(1)) if m else None
    return None


def _extract_email_address(text: str) -> str:
    """Extract an email address from command text."""
    m = re.search(r"[\w.+-]+@[\w.-]+\.\w+", text)
    return m.group(0) if m else ""


def _extract_after(text: str, *keywords) -> str:
    """Return text after the first matched keyword."""
    lower = text.lower()
    for kw in keywords:
        idx = lower.find(kw)
        if idx != -1:
            return text[idx + len(kw):].strip()
    return text.strip()


def _spoken_address(addr: str) -> str:
    return addr.replace("@", " at ").replace(".", " dot ")


DRAFT_TTL_SECONDS = 600.0      # it only ever sends on an explicit 'send it'; 3 minutes was too short for a real pause


def _stage_draft(orch, kind: str, to_addr: str, subject: str, body: str, **extra) -> bool:
    """Hold an outgoing email for the user's decision. Never blocks the action worker and never sends.

    The next message decides it: "send it", "cancel", "show it", "change it to ...". See ``handle_pending_mail_reply``.
    """
    orch.mail_draft = {"kind": kind, "to": to_addr, "subject": subject, "body": body,
                       "since": time.monotonic(), **extra}
    orch.send_to_ui("MAIL_COMPOSE_PREVIEW", {"to": to_addr, "subject": subject, "body": body})
    orch.speak(f"Draft ready. To {_spoken_address(to_addr)}, subject {subject or 'no subject'}. "
               "Say send it, cancel, or change it to something else.")
    return True


_FILLER = r"(?:please\s+|ok(?:ay)?\s+|yes\s+|yeah\s+|confirm\s+|and\s+|then\s+|go\s+ahead\s+and\s+|just\s+|now\s+)*"
_SEND_RE = re.compile(
    r"^" + _FILLER + r"(?:send(?:\s+(?:it|this|that|the\s+(?:mail|email|message)|mail|email|message))?(?:\s+now)?(?:\s+please)?"
    r"|yes|yeah|yep|go\s+ahead|do\s+it|confirm|approve)\s*[.!]?$", re.I)
_EXPLICIT_SEND_RE = re.compile(r"\bsend\b", re.I)


def _newer_question_open(orch, d: dict) -> bool:
    """Another question was asked after the draft (coding run, agent question): a bare 'yes' belongs to that one."""
    since = float(d.get("since", 0.0))
    for name in ("_coding_agent_pending", "agent_pending"):
        other = getattr(orch, name, None)
        if isinstance(other, dict) and float(other.get("since", 0.0)) > since:
            return True
    return False
_CANCEL_RE = re.compile(
    r"^(?:please\s+)?(?:cancel(?:\s+(?:it|that|the\s+(?:mail|email|draft)))?|discard(?:\s+(?:it|the\s+draft))?"
    r"|don'?t\s+send(?:\s+it)?|no|nope|never\s*mind|forget\s+it|abort|delete\s+(?:it|the\s+draft))\s*[.!]?$", re.I)
_SHOW_RE = re.compile(
    r"^(?:please\s+)?(?:read\s+(?:it|that|the\s+(?:mail|email|draft))(?:\s+back)?|show(?:\s+me)?\s+(?:it|the\s+(?:mail|email|draft))"
    r"|what\s+does\s+it\s+say)\s*[.!?]?$", re.I)
_SAVE_RE = re.compile(r"^(?:please\s+)?save\s+(?:it\s+)?(?:as\s+)?(?:a\s+)?draft\s*[.!]?$", re.I)
_EDIT_SUBJECT_RE = re.compile(r"^(?:change|set|make|update)\s+(?:the\s+)?subject\s+(?:to|as|say)?\s*(.+)$", re.I)
_EDIT_BODY_RE = re.compile(
    r"^(?:change|edit|make|update|rewrite)\s+(?:it|the\s+(?:mail|email|body|message|text))?\s*(?:to|so\s+it\s+says?|say|saying)\s+(.+)$", re.I)


def _live_draft(orch):
    d = getattr(orch, "mail_draft", None)
    if not isinstance(d, dict):
        return None
    if time.monotonic() - d.get("since", 0.0) > DRAFT_TTL_SECONDS:
        orch.mail_draft = None
        return None
    return d


def _send_staged(orch, d: dict) -> bool:
    eng = _email(orch)
    kind = d.get("kind", "send")
    if kind == "reply":
        result = eng.reply_email(to=d["to"], body=d["body"], subject=d.get("orig_subject"))
    elif kind == "forward":
        result = eng.forward_email(d["email_id"], d["to"], d.get("body", ""))
    else:
        result = eng.send_email(to=d["to"], subject=d["subject"], body=d["body"])
    failed = (not isinstance(result, str)) or result.lower().startswith(("failed", "error", "could not", "email credentials"))
    if failed:
        orch.speak(f"{result or 'The email could not be sent.'} I kept the draft: say send it to try again, or cancel.")
        d["since"] = time.monotonic()
        return True
    orch.mail_draft = None
    orch.speak(result)
    orch.send_to_ui("MAIL_SENT", {"to": d["to"], "subject": d["subject"], "body": d["body"]})
    return True


def handle_pending_mail_reply(orch, command: str):
    """Answer to a staged email. Returns a status string when consumed, or None to let normal routing continue."""
    d = _live_draft(orch)
    if d is None:
        return None
    text = (command or "").strip()
    if not text:
        return None
    try:
        if _SEND_RE.match(text):
            if not _EXPLICIT_SEND_RE.search(text) and _newer_question_open(orch, d):
                return None                        # "yes" answers the newer question, not the draft
            _send_staged(orch, d)
            return "executed"
        if _CANCEL_RE.match(text):
            orch.mail_draft = None
            orch.speak("Okay, I discarded the draft. Nothing was sent.")
            return "cancelled"
        if _SHOW_RE.match(text):
            orch.speak(f"To {_spoken_address(d['to'])}. Subject: {d['subject'] or 'none'}. {d['body']}")
            return "executed"
        if _SAVE_RE.match(text):
            result = _email(orch).save_draft(d["to"], d["subject"], d["body"])
            orch.mail_draft = None
            orch.speak(result if isinstance(result, str) and result else "Saved as a draft. Nothing was sent.")
            return "executed"
        m = _EDIT_SUBJECT_RE.match(text)
        if m:
            d["subject"], d["since"] = m.group(1).strip(), time.monotonic()
            orch.speak(f"Subject is now {d['subject']}. Say send it when you are ready.")
            return "executed"
        m = _EDIT_BODY_RE.match(text)
        if m and d.get("kind") != "forward":
            d["body"], d["since"] = m.group(1).strip(), time.monotonic()
            orch.speak("Updated the message. Say send it when you are ready.")
            return "executed"
    except Exception as e:  # noqa: BLE001
        log.error("pending mail reply failed: %s", e)
        orch.speak(f"I could not complete that: {e}")
        return "failed"
    return None


def handle_mail_send_pending(orch, c: str) -> bool:
    """"send it" / "send the mail" arrived with no draft staged: say so instead of improvising a plan."""
    d = _live_draft(orch)
    if d is not None:
        if handle_pending_mail_reply(orch, c) is not None:
            return True
        # A draft is waiting but the wording was not a clear "send it": never fail silently and never guess. Ask.
        orch.speak(f"I have a draft to {_spoken_address(d['to'])}. Say 'send it' to send it, or 'cancel' to discard it.")
        return True
    orch.speak("There is no email waiting to be sent. Say send email to an address about a topic, and I will draft it first.")
    return True


def _resolve_recipient(orch, eng, c: str) -> tuple[str, str]:
    """Return (validated_address, spoken_name). Names go through an address book if one exists."""
    from engines.email_engine import validate_address
    m = re.search(r"[\w.+-]+@[\w.-]+\.\w+", c)
    if m:
        return validate_address(m.group(0)), ""
    name_m = re.search(r"\bto\s+([A-Za-z][\w .'-]*?)(?:\s+(?:about|saying|with|subject|regarding|re:?)\b|\s*$)", c, re.I)
    name = name_m.group(1).strip() if name_m else ""
    if name:
        for owner in (eng, orch):
            lookup = getattr(owner, "lookup_contact", None)
            if callable(lookup):
                try:
                    found = validate_address(lookup(name) or "")
                except Exception:
                    found = ""
                if found:
                    return found, name
    return "", name


def _speak_emails(orch, emails: list[dict]) -> None:
    if not emails:
        orch.speak("No emails found.")
        return
    if "error" in emails[0]:
        orch.speak(emails[0]["error"])
        return
    for i, e in enumerate(emails, 1):
        orch.speak(
            f"Email {i}: From {e.get('from','?')}, "
            f"subject: {e.get('subject','(no subject)')}, "
            f"dated {e.get('date','?')}."
        )


# ─────────────────────────────────────────────────────────────────────────────
# Intent handlers
# ─────────────────────────────────────────────────────────────────────────────

def handle_mail_check(orch, c: str) -> bool:
    """List unread emails from inbox."""
    orch.send_to_ui("STATE", "PROCESSING")
    count_match = re.search(r"\b(\d+)\b", c)
    count = int(count_match.group(1)) if count_match else 5

    emails = _email(orch).get_unread_emails_detailed(count=count)
    if not emails or "error" in emails[0]:
        msg = emails[0].get("error", "No unread emails.") if emails else "No unread emails."
        orch.speak(msg)
        return True

    orch.speak(f"You have {len(emails)} unread email(s).")
    _speak_emails(orch, emails)
    # Send structured data to UI
    orch.send_to_ui("MAIL_INBOX", emails)
    try:
        orch.send_to_ui("MAIL_COUNT", str(len(emails)))
    except Exception as _e:
        logging.debug("[mail:handle_mail_check] %s", _e)
    return True


def handle_mail_count(orch, c: str) -> bool:
    """Say how many unread emails exist."""
    orch.send_to_ui("STATE", "PROCESSING")
    result = _email(orch).get_email_count()
    if "error" in result:
        orch.speak(result["error"])
    else:
        orch.speak(
            f"You have {result['unread']} unread email(s) out of {result['total']} total in your inbox."
        )
        try:
            orch.send_to_ui("MAIL_COUNT", str(result.get("unread", 0)))
        except Exception as _e:
            logging.debug("[mail:handle_mail_count] %s", _e)
    return True


def handle_mail_read(orch, c: str) -> bool:
    """Read a specific email by index or sender keyword."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)

    idx = _extract_number(c)
    # "open that mail" / "open it" → read the most recent email in the last inbox
    if not idx and re.search(r"\b(?:that|it|this)\b", c) and getattr(eng, "_last_inbox", None):
        idx = 1
    if not idx and any(w in c for w in ("last", "latest", "recent", "newest")):
        recent = eng.get_all_emails(count=1)
        if recent and "error" not in recent[0]:
            e = recent[-1]
            orch.speak(
                f"Latest email — from {e['from']}, "
                f"subject: {e['subject']}. "
                f"Body: {_readable(e)[:500]}"
            )
            orch.send_to_ui("MAIL_READ", e)
            return True
    if idx and eng._last_inbox:
        email_obj = eng.get_email_by_index(idx)
        if email_obj:
            orch.speak(
                f"Email {idx} — from {email_obj['from']}, "
                f"subject: {email_obj['subject']}. "
                f"Body: {_readable(email_obj)[:500]}"
            )
            eng.mark_as_read(email_obj["id"])
            orch.send_to_ui("MAIL_READ", email_obj)
            return True

    # No index — search by sender/keyword
    keyword = re.sub(
        r"\b(check|read|open|show|get|fetch|email|mail|from|by|the|my|last|latest|recent|an?)\b", "", c, flags=re.I
    ).strip()
    if keyword:
        results = eng.search_emails(keyword, count=3)
        if results and "error" not in results[0]:
            e = results[0]
            orch.speak(
                f"Found email from {e['from']}, subject: {e['subject']}. "
                f"Body: {_readable(e)[:500]}"
            )
            eng.mark_as_read(e["id"])
            orch.send_to_ui("MAIL_READ", e)
            return True

    # Fallback — just load inbox and read first
    orch.speak("Loading inbox. Use 'read email 1' to read by number, or 'read email from [name]' to search.")
    return handle_mail_check(orch, c)


def handle_mail_send(orch, c: str) -> bool:
    """Compose and send an email. Always reads back recipient + subject and asks to confirm."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    brain = _brain(orch)

    topic_match = re.search(r"\b(?:about|saying|regarding|re:?)\s+(.+)", c, re.I)
    topic = topic_match.group(1).strip() if topic_match else ""

    to_addr, name = _resolve_recipient(orch, eng, c)
    if not to_addr:
        if name:
            orch.speak(f"I don't have an email address for {name}. Please say the full address, "
                       "for example: send email to user@example.com about the meeting.")
        else:
            orch.speak("Please specify a valid recipient email address, for example: "
                       "send email to user@example.com about meeting reschedule.")
        return True

    if brain and topic:
        orch.speak(f"Composing an AI-drafted email to {to_addr} about: {topic}…")
        composed = eng.ai_compose(brain, to_addr, topic)
        if not composed:
            orch.speak("I couldn't write that email right now because the AI model didn't answer. Nothing was drafted or sent.")
            return True
        subject = composed.get("subject") or f"Re: {topic}"
        body = composed.get("body", topic)
    elif topic:
        subject, body = f"Re: {topic}", topic
    else:
        # No topic — open webmail compose (nothing is sent)
        url = eng.get_webmail_compose_url(to=to_addr)
        orch.speak(f"Opening Gmail compose window for {to_addr}.")
        import webbrowser
        webbrowser.open(url)
        return True

    return _stage_draft(orch, "send", to_addr, subject, body)


def handle_mail_reply(orch, c: str) -> bool:
    """Reply to the last fetched email or a specified one."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    brain = _brain(orch)

    idx = _extract_number(c)
    target = eng.get_email_by_index(idx) if idx else (eng._last_inbox[0] if eng._last_inbox else None)

    if not target:
        orch.speak("No email loaded to reply to. Check your inbox first with 'check mail'.")
        return True

    instruction = _extract_after(c, "reply with", "reply saying", "saying", "with")
    if not instruction or instruction.lower() in ("reply", ""):
        instruction = ""

    if brain:
        orch.speak(f"Drafting AI reply to {target['from']}…")
        body = eng.ai_draft_reply(brain, target, instruction)
        if not body:
            if not instruction:
                orch.speak("I couldn't write that reply right now because the AI model didn't answer. Nothing was sent.")
                return True
            body = instruction                     # the user's own words still make a usable reply
    else:
        body = instruction or "Thanks for your email."

    from engines.email_engine import validate_address
    reply_to = validate_address(_extract_email_address(target["from"]) or target["from"])
    if not reply_to:
        orch.speak("The sender's address looks unusual, so I did not reply.")
        return True
    subj = target.get("subject") or ""
    subj = subj if subj.lower().startswith("re:") else f"Re: {subj}"
    return _stage_draft(orch, "reply", reply_to, subj, body, orig_subject=target.get("subject"))


def handle_mail_forward(orch, c: str) -> bool:
    """Forward an email to another address."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)

    to_addr, _name = _resolve_recipient(orch, eng, c)
    idx = _extract_number(c)
    target = eng.get_email_by_index(idx) if idx else (eng._last_inbox[0] if eng._last_inbox else None)

    if not target:
        orch.speak("No email to forward. Check your inbox first.")
        return True
    if not to_addr:
        orch.speak("Please specify a valid recipient email address.")
        return True

    note_match = re.search(r"\b(?:note|saying|with note|adding)\s+(.+)", c, re.I)
    note = note_match.group(1).strip() if note_match else ""

    return _stage_draft(orch, "forward", to_addr, f"Fwd: {target.get('subject', '')}", note, email_id=target["id"])


def handle_mail_search(orch, c: str) -> bool:
    """Search inbox for a keyword."""
    orch.send_to_ui("STATE", "PROCESSING")
    query = re.sub(
        r"\b(search|find|look for|in|my|inbox|emails?|mails?)\b", "", c, flags=re.I
    ).strip()
    if not query:
        orch.speak("Please tell me what to search for, e.g. 'search emails about invoice'.")
        return True

    results = _email(orch).search_emails(query, count=5)
    if not results or "error" in results[0]:
        orch.speak(results[0].get("error", "No results.") if results else "No results.")
        return True

    orch.speak(f"Found {len(results)} email(s) matching '{query}'.")
    _speak_emails(orch, results)
    orch.send_to_ui("MAIL_SEARCH", {"query": query, "results": results})
    return True


def handle_mail_delete(orch, c: str) -> bool:
    """Delete an email by number."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    idx = _extract_number(c)
    target = eng.get_email_by_index(idx) if idx else (eng._last_inbox[0] if eng._last_inbox else None)
    if not target:
        orch.speak("No email selected. Use 'delete email 2' to specify one.")
        return True
    result = eng.delete_email(target["id"])
    orch.speak(result)
    return True


def handle_mail_archive(orch, c: str) -> bool:
    """Archive an email by number."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    idx = _extract_number(c)
    target = eng.get_email_by_index(idx) if idx else (eng._last_inbox[0] if eng._last_inbox else None)
    if not target:
        orch.speak("No email selected. Use 'archive email 2' to specify one.")
        return True
    result = eng.archive_email(target["id"])
    orch.speak(result)
    return True


def handle_mail_mark_read(orch, c: str) -> bool:
    """Mark an email as read."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    idx = _extract_number(c)
    target = eng.get_email_by_index(idx) if idx else (eng._last_inbox[0] if eng._last_inbox else None)
    if not target:
        orch.speak("No email selected.")
        return True
    result = eng.mark_as_read(target["id"])
    orch.speak(result)
    return True


def handle_mail_draft(orch, c: str) -> bool:
    """Save an email as a draft."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    brain = _brain(orch)

    to_addr = _extract_email_address(c)
    topic_match = re.search(r"\b(?:about|regarding|re:?)\s+(.+)", c, re.I)
    topic = topic_match.group(1).strip() if topic_match else "Draft"

    if brain and to_addr and topic:
        composed = eng.ai_compose(brain, to_addr, topic) or {"subject": f"Re: {topic}", "body": topic}
        result = eng.save_draft(to_addr, composed.get("subject", topic), composed.get("body", ""))
    elif to_addr:
        result = eng.save_draft(to_addr, f"Re: {topic}", topic)
    else:
        orch.speak("Please specify recipient and topic, e.g. 'draft email to user@example.com about project update'.")
        return True

    orch.speak(result)
    return True


def handle_mail_sent(orch, c: str) -> bool:
    """Show sent emails."""
    orch.send_to_ui("STATE", "PROCESSING")
    count_match = re.search(r"\b(\d+)\b", c)
    count = int(count_match.group(1)) if count_match else 5
    emails = _email(orch).get_sent_emails(count=count)
    if not emails or "error" in emails[0]:
        orch.speak(emails[0].get("error", "No sent emails.") if emails else "No sent emails.")
        return True
    orch.speak(f"Here are your {len(emails)} most recent sent email(s).")
    _speak_emails(orch, emails)
    orch.send_to_ui("MAIL_SENT_LIST", emails)
    return True


def handle_mail_folders(orch, c: str) -> bool:
    """List available email folders."""
    orch.send_to_ui("STATE", "PROCESSING")
    folders = _email(orch).get_folders()
    if not folders:
        orch.speak("Could not list folders. Check your email configuration.")
        return True
    orch.speak(f"Your mailbox has {len(folders)} folders: {', '.join(folders[:10])}.")
    return True


def handle_mail_summarize(orch, c: str) -> bool:
    """AI-powered summary of the inbox or a specific targeted email."""
    orch.send_to_ui("STATE", "PROCESSING")
    brain = _brain(orch)
    if not brain:
        return handle_mail_check(orch, c)

    eng = _email(orch)
    c_lower = c.lower()

    # Check if the user is targeting a specific email (e.g. "that hdfc mail", "latest mail", "email 1")
    is_inbox_wide = any(phrase in c_lower for phrase in ("my inbox", "all emails", "all mail", "inbox summary", "whole inbox"))

    target_email = None
    if not is_inbox_wide:
        words = re.findall(r"\b[a-zA-Z0-9_-]+\b", c_lower)
        stop_words = {
            "summarize", "summary", "that", "this", "the", "mail", "email", "in", "simple",
            "what", "i", "need", "to", "do", "latest", "recent", "my", "me", "a", "an", "for", "please", "about"
        }
        keywords = [w for w in words if w not in stop_words]

        # Check last-read or cached inbox first
        cached = getattr(eng, "_last_inbox", []) or []
        for kw in keywords:
            for item in cached:
                sender = item.get("from", "").lower()
                subj = item.get("subject", "").lower()
                if kw in sender or kw in subj:
                    target_email = item
                    break
            if target_email:
                break

        # If not found in cache, search directly via IMAP
        if not target_email and keywords:
            try:
                search_res = eng.search_emails(keywords[0], count=3)
                if search_res and "error" not in search_res[0]:
                    target_email = search_res[0]
            except Exception as _e:
                logging.debug("[mail:search_target] %s", _e)

        # 2. If user referred to "latest", "that", "this", or "last" without specific sender keyword
        if not target_email and any(w in c_lower for w in ("latest", "last", "that", "this", "it")):
            if cached:
                target_email = cached[0]
            else:
                try:
                    recent = eng.get_unread_emails_detailed(count=1)
                    if recent and "error" not in recent[0]:
                        target_email = recent[0]
                except Exception as _e:
                    logging.debug("[mail:recent_target] %s", _e)

    if target_email:
        sender = target_email.get("from", "Unknown")
        subject = target_email.get("subject", "No subject")
        body = _readable(target_email)[:3000]
        prompt = (
            f"You are Flexie, a helpful assistant. The user wants a summary of this email.\n"
            f"Email Details:\n"
            f"- From: {sender}\n"
            f"- Subject: {subject}\n"
            f"- Content:\n{body}\n\n"
            f"User's Question / Request: {c}\n\n"
            "Say what the email actually says: who wants what, amounts, dates and deadlines, and what the user "
            "needs to do (if anything). Never describe the email ('it contains', 'it mentions'): state the content. "
            "Ignore addresses, PIN codes, legal footers and marketing text. Natural spoken English, short."
        )
        try:
            summary = brain.ask(prompt)
        except Exception:
            summary = f"Email from {sender} with subject '{subject}'. Preview: {body[:150]}"
        orch.speak(summary)
        orch.send_to_ui("MAIL_SUMMARY", {"summary": summary, "email": target_email})
        return True

    orch.speak("Summarizing your inbox with AI…")
    summary = eng.ai_summarize_inbox(brain, count=5)
    orch.speak(summary)
    orch.send_to_ui("MAIL_SUMMARY", {"summary": summary})
    return True


def handle_mail_compose(orch, c: str) -> bool:
    """AI-compose a new email and optionally send it."""
    orch.send_to_ui("STATE", "PROCESSING")
    eng = _email(orch)
    brain = _brain(orch)

    to_addr = _extract_email_address(c)
    topic_match = re.search(r"\b(?:about|regarding|re:?|compose|write|draft)\s+(.+)", c, re.I)
    topic = topic_match.group(1).strip() if topic_match else ""

    if not to_addr and not topic:
        orch.speak("Please specify a recipient and topic, e.g. 'compose email to user@example.com about Q4 results'.")
        return True

    if brain:
        composed = eng.ai_compose(brain, to_addr or "?", topic)
        if not composed:
            orch.speak("I couldn't write that email right now because the AI model didn't answer. Nothing was drafted.")
            return True
        orch.speak(
            f"Composed email. Subject: {composed['subject']}. "
            f"Body preview: {composed['body'][:120]}… "
            f"Say 'send it' to send or 'save as draft' to save."
        )
        if to_addr:
            orch.mail_draft = {"kind": "send", "to": to_addr, "subject": composed.get("subject", ""),
                               "body": composed.get("body", ""), "since": time.monotonic()}
        orch.send_to_ui("MAIL_COMPOSE_PREVIEW", {"to": to_addr, **composed})
    else:
        url = eng.get_webmail_compose_url(to=to_addr, subject=topic)
        orch.speak(f"Opening Gmail composer for {to_addr}.")
        import webbrowser
        webbrowser.open(url)

    return True


# ─────────────────────────────────────────────────────────────────────────────
# Main dispatcher called from core/handlers/dispatcher.py
# ─────────────────────────────────────────────────────────────────────────────

def handle_mail(orch, intent: str, c: str) -> bool:
    """Route mail intents to the appropriate sub-handler."""
    try:
        if intent in ("mail_check", "gmail", "check_mail", "inbox"):
            return handle_mail_check(orch, c)
        if intent == "mail_count":
            return handle_mail_count(orch, c)
        if intent == "mail_read":
            return handle_mail_read(orch, c)
        if intent == "mail_send":
            return handle_mail_send(orch, c)
        if intent == "mail_reply":
            return handle_mail_reply(orch, c)
        if intent == "mail_forward":
            return handle_mail_forward(orch, c)
        if intent == "mail_search":
            return handle_mail_search(orch, c)
        if intent == "mail_delete":
            return handle_mail_delete(orch, c)
        if intent == "mail_archive":
            return handle_mail_archive(orch, c)
        if intent == "mail_mark_read":
            return handle_mail_mark_read(orch, c)
        if intent == "mail_draft":
            return handle_mail_draft(orch, c)
        if intent == "mail_sent":
            return handle_mail_sent(orch, c)
        if intent == "mail_folders":
            return handle_mail_folders(orch, c)
        if intent == "mail_summarize":
            return handle_mail_summarize(orch, c)
        if intent == "mail_compose":
            return handle_mail_compose(orch, c)
        if intent == "mail_send_pending":
            return handle_mail_send_pending(orch, c)
        # Fallback
        return handle_mail_check(orch, c)
    except Exception as e:
        log.error("handle_mail(%s): %s", intent, e)
        orch.speak(f"Mail error: {e}")
        return False
