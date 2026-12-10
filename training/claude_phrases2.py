"""Claude-authored phrases for the intents that were thin after cleaning (under 25 training rows).

  python -m training.claude_phrases2        writes training/data/extras7.jsonl   (rows: {intent, command, paraphrases})

Same rules as claude_phrases.py: English only, one canonical command per intent (the first candidate the keyword router maps to that
intent is used, so the translator target is always executable), every detail of the canonical survives in its wordings, and the
wordings mix casual, polite, impatient, very short, indirect and speech-recognition slips.
"""
from __future__ import annotations

import json

from training.make_dataset import DATA

P = {
    "browser_control": (["scroll down"], [
        "scroll down a bit", "page down", "go down the page", "move the page down", "scroll the page down please", "can you scroll down",
        "scroll further down", "scrol down", "take me down the page", "scroll down for me", "keep scrolling down", "scroll down the page a little"]),
    "mail_read": (["read my latest email"], [
        "read me my latest email", "read the newest email", "what does my latest mail say", "open and read my last email", "read out the most recent mail",
        "can you read my latest email", "tell me what the last email says", "read my newest message", "read that latest email aloud", "what's in my latest email",
        "read the last mail i got", "read latest mail"]),
    "mail_count": (["how many unread emails do i have", "count my unread emails", "how many emails do i have"], [
        "how many unread mails are there", "number of unread emails", "tell me how many emails are unread", "count the unread mail", "how many new emails",
        "do i have many unread emails", "unread email count please", "how many emails are waiting for me", "what's my unread count", "how many mails haven't i read",
        "count my new emails", "how much unread mail do i have"]),
    "mail_check": (["check my email"], [
        "check my mail", "any new emails", "look at my inbox", "do i have new mail", "see if i got any email", "check the inbox", "what's new in my email",
        "anything new in my mailbox", "pull up my emails", "check email please", "have i got mail", "chek my emails"]),
    "mail_summarize": (["summarize my emails"], [
        "give me a summary of my emails", "summarise my inbox", "sum up my emails", "what are my emails about in short", "brief me on my email",
        "tldr my inbox", "quick summary of my mail", "can you summarize my unread mail", "summarize my inbox for me", "boil my emails down",
        "digest my emails", "give me the gist of my emails"]),
    "mail_search": (["search my mail for invoice"], [
        "find emails about invoice", "look for invoice in my email", "search my inbox for invoice", "any mail mentioning invoice", "find the invoice email",
        "look up invoice in my mail", "search emails for invoice", "show me emails with the word invoice", "dig up the invoice mail", "find mail containing invoice",
        "search my email for the word invoice", "hunt for invoice in my inbox"]),
    "pomodoro": (["start a pomodoro"], [
        "start a pomodoro timer", "begin a pomodoro session", "pomodoro please", "start pomodoro", "kick off a pomodoro", "i want to do a pomodoro",
        "set up a pomodoro", "run a 25 minute pomodoro", "start a focus session with pomodoro", "pomodoro time", "launch a pomodoro", "lets do a pomodoro"]),
    "vision_analyze": (["what is on my screen"], [
        "what's on my screen right now", "look at my screen and tell me what you see", "describe my screen", "what am i looking at", "analyze my screen",
        "tell me what is on the display", "read what's on my screen", "explain what is showing on my screen", "can you see my screen, what's there",
        "what do you see on my screen", "check my screen and describe it", "screen description please"]),
    "file_rename": (["rename the file report to final"], [
        "rename report to final", "change the file name report to final", "can you rename the report file to final", "call the file report final instead",
        "rename the report file as final", "make the file report be named final", "rename my report file to final", "give the file report the name final",
        "change report's name to final", "rename the document report to final", "retitle the file report to final", "rename file report into final"]),
    "news": (["show me the news"], [
        "what's in the news", "tell me the latest news", "give me today's headlines", "news please", "any news today", "read me the headlines",
        "what's happening in the world", "latest headlines", "get me the news", "what are the top stories", "update me on the news", "show the news"]),
    "password": (["generate a password"], [
        "make me a password", "create a strong password", "give me a random password", "i need a new password generated", "generate a secure password",
        "come up with a password for me", "password generator please", "make a random password", "can you generate a strong password", "create a password",
        "suggest a secure password", "generate me a pass word"]),
    "power": (["shut down the computer"], [
        "shutdown the pc", "turn off the computer", "power off my laptop", "shut the computer down", "switch off the pc", "please shut down my computer",
        "i want to shut down", "power down the machine", "turn the pc off", "shut down my laptop now", "can you shut down the computer", "shutdown my computer"]),
    "code_gen": (["write a python function to sort a list"], [
        "write me a python function that sorts a list", "give me python code to sort a list", "python function for sorting a list", "code a python list sorter",
        "can you write python code to sort a list", "create a function in python to sort a list", "i need a python function to sort a list",
        "write a function that sorts a list in python", "show me how to sort a list in python with a function", "make a python sort function for a list",
        "generate python code that sorts a list", "write python to sort a list"]),
    "browser_navigate": (["go to google.com"], [
        "open google.com", "navigate to google.com", "take me to google.com", "visit google.com", "browse to google.com", "load google.com",
        "pull up google.com", "head to google.com", "open the website google.com", "go to the site google.com", "can you open google.com in the browser",
        "get me to google.com"]),
    "age_calc": (["how old am i if i was born in 1999"], [
        "i was born in 1999, how old am i", "calculate my age, born 1999", "what's my age if i was born in 1999", "age for birth year 1999",
        "work out my age, i'm born in 1999", "how old is someone born in 1999", "born in 1999, what age am i now", "tell me my age born 1999",
        "if i was born in 1999 how old would i be", "compute age from 1999", "my birth year is 1999, what's my age", "age calculator 1999"]),
    "qr_code": (["generate a qr code for example"], [
        "make a qr code for example", "create a qr code of example", "qr code for example please", "i need a qr code that says example", "generate qr for example",
        "can you make a qr code for example", "turn example into a qr code", "produce a qr code for example", "build a qr code for example",
        "qr code with the text example", "get me a qr code for example", "make me a qr of example"]),
    "tip_calc": (["calculate tip on 50"], [
        "what's the tip on 50", "tip for a 50 bill", "work out the tip on 50", "how much should i tip on 50", "figure out the tip on 50 dollars",
        "tip calculator 50", "calculate the tip for 50", "how much is the tip on a 50 meal", "compute tip on 50", "what tip do i leave on 50",
        "tip on fifty", "help me tip on a 50 bill"]),
    "take_note": (["take a note buy milk"], [
        "note down buy milk", "write a note buy milk", "remember to buy milk in my notes", "jot down buy milk", "make a note to buy milk", "save a note buy milk",
        "add a note buy milk", "note that i need to buy milk", "put buy milk in my notes", "create a note saying buy milk", "write down buy milk", "note buy milk"]),
    "dev_build": (["build me a todo app"], [
        "make me a todo app", "create a todo app for me", "i want a todo app built", "can you build a todo app", "develop a todo application",
        "code up a todo app", "build a to-do app", "generate a todo app project", "set up a todo app for me", "build me a simple todo app",
        "i need a todo app, build it", "make a todo list app"]),
}


def main() -> None:
    from core.router import IntentRouter
    router = IntentRouter()
    rows, bad = [], []
    for intent, (cands, phrases) in P.items():
        canon = next((c for c in cands if router.route(c)[0] == intent), None)
        if canon is None:
            bad.append((intent, cands, [router.route(c)[0] for c in cands]))
            continue
        rows.append({"intent": intent, "command": canon, "paraphrases": [p for p in dict.fromkeys(phrases) if p != canon]})
    (DATA / "extras7.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + chr(10) for r in rows), encoding="utf-8")
    print(f"extras7: {len(rows)} intents, {sum(len(r['paraphrases']) for r in rows)} phrases; canonical not confirmed by the router: {bad}")


if __name__ == "__main__":
    main()
