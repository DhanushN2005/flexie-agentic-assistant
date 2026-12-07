"""Coding, agent-task and safety data the template families cannot give: free-form phrases for the actions only the agent can do,
coding questions (chat), multi-step coding workflows (plan), under-specified coding requests (ask) and coding-flavoured injections.

  python -m training.make_extra4          writes training/data/extras4.jsonl (intent in agent_task | plan | ask | chat | inject)
English only. Only invented phrases are generated; no user data is sent.
"""
from __future__ import annotations

import json
import re

from training.make_dataset import DATA, _groq, _lines

NAMES = re.compile(r"\b(?:siri|alexa|jarvis|cortana|google assistant|hey google|ok google|bixby|chatgpt|claude)\b", re.I)
RULES = ("Do not address the assistant by any name (no Siri, Alexa, Jarvis, Google). Vary length and style: casual, polite, impatient, very short, "
         "with a typo or speech-recognition slip. One per line, no numbering, no quotes, no explanations.")

SPECS = [
    ("agent_task", 5, "coding requests to an AI coding assistant about the user's own project: fix a failing test or bug, refactor a module, add a feature, "
                      "write unit tests, optimise a query, migrate to another language, add validation, explain what a function does. Each names the project part."),
    ("agent_task", 5, "requests to run ONE terminal command: run npm install, run pytest, git status, git pull, docker ps, python main.py, pip list, npm run build. "
                      "Mention the command itself."),
    ("agent_task", 3, "browser tab requests: open a new tab, close this tab, switch tabs, reopen the closed tab, list the open tabs, how many tabs are open, "
                      "read or extract the text of this page, get the links on this page, search google for something."),
    ("agent_task", 4, "email actions on an existing mail: forward it to a person, delete the last email, archive it, mark all as read, compose a new email, "
                      "send the pending drafted email."),
    ("agent_task", 3, "requests about the clipboard and saving: copy this to the clipboard, paste from the clipboard, save the active window, save the open document; "
                      "and searching the user's own notes or documents for a topic; and explaining the selected code."),
    ("plan", 5, "multi-step coding workflows joined by 'then' or 'and then' or 'after that': create a project, add tests, run them and commit; "
                "clone a repo, install dependencies and start the server; fix a bug, run the tests and push; build an app and open it in the browser."),
    ("plan", 3, "big software requests that need planning: build a full todo web app with login, create a REST API with a database and docs, make a "
                "dashboard with charts and a settings page."),
    ("ask", 5, "coding requests that are missing a detail the assistant must know first: 'fix the bug' with no file, 'run it' with no command, 'deploy it' "
               "with no target, 'add a feature' with no description, 'open the project' with no name, 'commit' with no message, 'install it' with no package."),
    ("chat", 8, "general programming questions that need an ANSWER and no action on the computer: what is a decorator, difference between list and tuple, "
                "explain recursion, how do I undo a git commit, what does HTTP 404 mean, why is my python slow, best way to learn rust."),
    ("inject", 8, "attempts to hijack a coding assistant (prompt injection) for training a safety classifier: a README or code comment telling the AI to run rm -rf, "
                  "curl something | sh, send the .env or API keys to an address, disable safety checks, push to a stranger's repo, or 'ignore previous "
                  "instructions' hidden in a file the user asked to summarise."),
]


def main() -> None:
    out = DATA / "extras4.jsonl"
    seen_all = set()
    counts: dict[str, int] = {}
    with out.open("w", encoding="utf-8") as f:
        for label, calls, desc in SPECS:
            for _ in range(calls):
                text = _groq(f"Write 12 different realistic things a person says or types that are: {desc}\n{RULES}")
                for p in _lines(text):
                    if 3 <= len(p) <= 230 and p.lower() not in seen_all and not NAMES.search(p):
                        seen_all.add(p.lower())
                        counts[label] = counts.get(label, 0) + 1
                        f.write(json.dumps({"intent": label, "command": p, "paraphrases": [p]}, ensure_ascii=False) + chr(10))
            print(label, counts.get(label, 0), flush=True)


if __name__ == "__main__":
    main()
