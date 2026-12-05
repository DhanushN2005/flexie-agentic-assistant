# Agentic layer

The model now understands the request and calls tools. The keyword router is unchanged and is the fallback.
Nothing was removed: every old command still works through the same router, safety check and danger gate.

## How a command flows

```
user text -> keyword router scores it (as before)
   -> gate (core/agent/gate.py): agent only if the router is unsure, the sentence has several actions, or it landed in a
      vague bucket (chat, research, automation...). Exact commands ("set volume to 40") never wait for a model.
   -> agent loop (core/agent/loop.py): model returns ONE JSON action per turn
        {"tool": ..} call a tool | {"final": ..} speak and finish | {"ask": ..} ask one question | {"chat": true} hand back
   -> tools (core/agent/tools.py)
        run_command   rewrites the wish into a canonical command and sends it through controller -> safety -> danger gate ->
                      keyword router -> handler. This keeps ALL existing functions available to the agent.
        mail_search / mail_read / mail_sent_check   inbox AND sent, cleaned text
        mail_stage    stage an email for approval (never sends)
        calendar_event / meet_new   open a pre-filled Google Calendar event / meet.new (the user presses Save)
        current_time
   -> any failure BEFORE the agent did something falls through to the unchanged keyword path
```

## Safety properties
- At most 6 model calls and 75 s per request; the same call three times (or A-B-A-B) stops the loop.
- Stop (typed, dashboard, phone, voice) ends it at the next step and silences its speech.
- The agent never invents an address or detail; missing ones become a question, and the answer resumes the same task.
- Sending, deleting and inviting are never silent: `mail_stage` waits for "send it"; `run_command` goes through the danger gate.
- Offline (no internet and no Ollama) the agent steps aside; the keyword path behaves exactly as before.

## Switches
`FLEXIE_AGENT=off|shadow|on` (default on). `off` is the old behaviour. `shadow` runs the agent in the background and
logs what it would have done next to the keyword result in `.flexie_agent_shadow.jsonl` (local, git-ignored).
Tests run with it off unless a test turns it on.

## Mail
`engines/mail_clean.py` strips HTML, quoted replies, signatures, footers, postal-address and registration blocks, tracking
text and bare links, and keeps sentences, dates, amounts and names. Previews, summaries and "read it" use the cleaned text;
HTML-only mail no longer reads as empty. `EmailEngine.search_mail` searches inbox, sent or both by words, sender,
recipient and age; `find_sent_to` answers "have I sent a mail to X".

## Not done yet (see AGENT_UPGRADE_PLAN.md)
- Laya decision model and a local quantized generator (Ollama is not installed on this PC; the agent uses the same provider
  chain as the rest of Flexie, local first when available).
- Creating the Meet link by API (needs a Google OAuth client from you). Today it opens a pre-filled page.
- A persisted step-by-step project playbook; today the agent asks what the project should contain, then hands the full
  description to the existing build system (folder, VS Code, browser).
- One shared "pending question" object for mail drafts, agent questions and coding-agent questions (three separate ones now).
- The old compound-command executor (retries, critic) is untouched; the agent sidesteps it, it does not replace it.
