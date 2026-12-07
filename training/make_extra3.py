"""More data for the weak classes: plan, ask, negations / questions about commands (chat), and acts without the obvious verb.

  python -m training.make_extra3          writes training/data/extras3.jsonl (rows: intent in plan|ask|chat|<act intent>)
"""
from __future__ import annotations

import json

from training.make_dataset import DATA, _groq, _lines

SPECS = [
    ("plan", 22, "requests that need SEVERAL steps in a row (open an app then do something in it, check mail then summarize then reply, search then open a result, build a whole app or website, organise many files). Use 'then', 'and then', 'after that', or a big project."),
    ("ask", 22, "action requests that are MISSING a detail the assistant needs before it can act: 'open' with no app, 'send a mail' without who or what, 'remind me' without when, 'delete the file' without which, 'call' without who, 'schedule a meeting' with no time, 'play something' unclear. Include some one-word or two-word fragments."),
    ("chat", 22, "NEGATIONS and QUESTIONS ABOUT a command that must NOT trigger it: 'don't delete my files', 'do not shut down the pc', 'never send that mail', 'how do I delete a file', 'what does shutdown do', 'what happens if I format my drive', 'is it safe to restart', 'would it be bad to wipe everything', plus normal chit-chat and knowledge questions."),
]


def main() -> None:
    out = DATA / "extras3.jsonl"
    with out.open("w", encoding="utf-8") as f:
        for label, calls, desc in SPECS:
            seen = set()
            for _ in range(calls):
                text = _groq(f"Write 12 different realistic things a person says or types to a voice assistant that are: {desc}\n"
                             "Vary length and style (casual, polite, typos, Hinglish, voice-recognition slips). "
                             "One per line, no numbering, no quotes, no explanations.")
                for p in _lines(text):
                    if 2 <= len(p) <= 220 and p.lower() not in seen:
                        seen.add(p.lower())
                        f.write(json.dumps({"intent": label, "command": p, "paraphrases": [p]}, ensure_ascii=False) + "\n")
            print(label, len(seen), flush=True)


if __name__ == "__main__":
    main()
