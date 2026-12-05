# Flexie: from keyword router to a conversational agent (plan)

Written December 2026 from reading the code and running the router on sample phrases. Nothing here is built yet.

## Status (December 2026)

Built and tested, additive, keyword router kept as fallback (details in AGENTIC_LAYER.md): agent loop with step/time limits
and loop guard (P0 for agent-handled commands), model-based understanding with tools (P1, model only, no Laya yet), mail that
reads real content plus inbox/sent search (P2), calendar and Meet via pre-filled pages (P3 step 1), project intake via the
agent plus the existing build system (P4, partial), stop handling and staged mail (earlier). Not built: Laya, a local
quantized model, Meet by API, persisted project playbook, unified pending-question object, offline speech.

## 1. What Flexie does today (measured)

Routing order in `core/orchestrator.py::_handle_command_impl`: regex router (`core/router.py`, `NL_OVERRIDES`, first match wins)
-> if confidence < 0.8 and online, `route_dynamic` (one LLM call that picks an intent) -> optional `HybridRouter` +
`GoalPlanner` for compound commands -> `execute_workflow`. Everything runs on ONE action worker; a watchdog replaces it after 90 s.

I ran the real router on phrases that carry no keyword:

| Phrase | Router result | Problem |
|---|---|---|
| "i want a web dashboard about me" | `conversational` 0.0 | never reaches the build system |
| "i need something to show my stats online" | `conversational` 0.0 | same |
| "have i sent a mail to dhanush.n@adya.ai" | `conversational` 0.0 | mail search is never attempted |
| "what did bank say in the last mail" | `conversational` 0.0 | only the word "summarize" reaches mail |
| "create a google meet for tomorrow 5pm with john" | `research` 0.85 | web search instead of a meeting |
| "schedule a meeting with the team on friday" | `automation` 0.9 | a saved rule, not a calendar event |
| "open chrome then search cats then play a song then mail me the result" | `play_youtube` 0.97 | one regex wins and the other three steps are ignored |

So the answer to "does it understand without keywords" is no: understanding is regex first, and the LLM is only a fallback
for low confidence. A high-confidence wrong regex (last row) silently beats it.

### Google Meet / calendar
There is no calendar or Meet code. No Google API client, no OAuth. "calendar" appears only in app-builder prompts.

### Mail summary reads boilerplate
- `engines/email_engine.py::_extract_body` takes the first `text/plain` part. HTML-only mail gives an empty body.
- The preview is the first 300 characters of the raw body, and the inbox summary uses 150 of them. Real mails start with
  header blocks, dates, postal addresses, PIN codes and logos, so the model summarises that and says "it contains ...".
- No stripping of quoted replies, signatures, footers, unsubscribe text or tracking blocks.
- "Have I sent X to Y": `get_sent_emails` and `search_emails` exist but nothing routes a question to them.

### Why more than two commands stick or loop
- Compound detection is regex (`workflow_parser`, `HybridRouter.COMPLEX_PATTERNS`); a strong single-intent regex pre-empts it.
- Each step has up to 2 verify retries, then the critic, then one rephrased retry of every failed step. Four steps at
  10-20 s each pass the 90 s watchdog, which speaks "System Intervention", abandons the worker and leaves the plan half run.
- Planning depth is capped at 2, but a step that comes back as `complex` falls back to `conversational`, and the LLM
  planner can invent steps (the "attach mail.pdf" plan).
- Until today stop did not stop any of this (fixed: `core/interrupts.py`).

### Building a project
Pieces exist: job system (`core/jobs`: planner, generator, verifier, VS Code and browser launch), coding-agent gate
(`core/handlers/coding_agent.py`: asks which agent), referents ("open it"). Missing: a vague request never triggers them,
the job system asks for requirements only when the description has fewer than two words, and the sequence
folder -> VS Code -> requirements -> agent -> review -> browser is not one resumable flow.

## 2. How other assistants handle it (general patterns)

I did not research any specific open-source assistant for this page, so only the well-known patterns are listed.

- **Claude-style tool agents:** the model is given a catalogue of tools with typed arguments. It reads the request in
  context, decides which tool to call, sees the result, and decides the next step, until done or it needs to ask. No
  keyword table. Memory is the conversation plus stored notes. Clarifying questions are part of the loop.
- **Alexa-style (classic):** intent + slot understanding, then a dialog manager. If a required slot is missing ("what time?")
  it asks; risky actions get a confirmation. Skills are registered capabilities with schemas. Newer Alexa routes free-form
  requests to an LLM that picks among those registered APIs.
- **Common core:** (1) understand with a model, not patterns, (2) a registry of typed capabilities, (3) a loop that observes
  results, (4) a state machine for open questions ("which agent?", "send it?"), (5) hard budgets and loop detection.

Flexie already has pieces of 2-5 (`tool_registry`, `agent_executor`, `run_budget`, pending-question hooks). The gap is 1
and the glue.

## 3. Target design

```
user text (+ recent turns, referents, open question)
   -> Decide (Laya, CPU, ~0.2-0.5 s): stop / yes / no / which capability / confidence, from a closed list
   -> Fill slots: small generator model (Ollama, JSON schema) fills ONLY the chosen capability's arguments
        (recipient, time, topic). Laya cannot extract free text, the generator cannot be trusted to route alone.
        - exact commands still take the regex fast path (open chrome, volume 40), only when confidence is high AND
          the whole sentence is consumed (no leftover clauses)
   -> missing slot? ask ONE short question, keep state, resume on the answer
   -> Plan (visible checklist, max 8 steps) -> Act one step -> Observe -> continue / replan once / stop and ask
   -> irreversible step (send, delete, pay) = stage and confirm; everything else just runs
   -> budgets: wall time per step and per plan, max tool calls, repeated (tool,args) = stop and tell the user
   -> every stage checks stop_event (done) and narrates progress as it goes
```

## 4. Phases (in order of value)

**P0. Stop the sticking (small, do first)**
- Compound sentences: split by clauses BEFORE intent regex; each clause routed on its own.
- One plan budget from `core/run_budget.py` (time and steps); the watchdog fires per step, not per plan.
- Remove the blanket "rephrase and retry failed steps"; one targeted retry only for retryable errors, then report which
  step failed and why, and continue with independent steps.
- Loop detector: same tool + args twice in a plan = stop and ask.
- Narrate: "Step 2 of 4: searching cats" on the UI stream, so it never looks hung.
- Acceptance: the 4-clause sentence above runs all four steps or names the one that failed; never triggers the watchdog.

**P1. Understand without keywords (core of the request)**
- Capability catalogue generated from the handler registry: name, one-line purpose, typed args.
- Stage 1, **decide with Laya** (`core/understand.py`, loaded once, CPU, no VRAM): input = the sentence + the last turn +
  the open question; output = one capability from the catalogue (plus "none/chat"), and a confidence. Also the closed
  questions "is this a stop / yes / no / cancel". Below the confidence threshold, ask ONE short question instead of guessing.
- Stage 2, **fill slots with the generator model**: one call with only the chosen capability's schema, temperature 0, JSON
  schema output, validated; a missing required slot becomes the question to ask ("who should I send it to?").
- If Laya cannot do open-set routing well enough (it is built for closed choices over short text), shortlist the top 5
  capabilities by embedding or regex hint and let Laya choose among those; if it still misses the targets, drop Laya and
  use the generator alone (the bake-off decides, section 5).
- Offline fallback: current regex router (unchanged), so nothing regresses if a model is missing.
- Jev is skipped for now: proprietary and API-only, so it conflicts with the no-third-party, works-offline rules. Revisit
  only if you ever allow a cloud decision step.
- Acceptance: a 60-phrase paraphrase set (no trigger words) in `evals/tasks/` must route correctly, including every
  row of the table in section 1. Run it in CI against a fake model plus a nightly real-model run.

**P2. Mail that understands content**
- Cleaner `_extract_body`: prefer plain text, else HTML to text; remove quoted replies, signatures, footers,
  unsubscribe, tracking, address and PIN-code blocks; keep dates and amounts that are part of the message.
- Summary prompt: "state who wants what, deadlines, amounts, decisions needed; never describe the message, say its content".
  Use up to about 4,000 characters of cleaned body, not 150.
- Questions as capabilities: `mail.search(query, folder, sender, since)` covering inbox AND sent ("have I sent a mail to
  X" = search sent for X, answer yes/no with date and subject), `mail.read`, `mail.summarize`.
- Triage: Laya answers "does this mail ask me to do something / is it urgent / is it promotional" on the first ~1,000
  tokens of the CLEANED body (its context is short), so the summary can lead with what needs action.
- Sending stays staged (done today).
- Acceptance: fixtures of 10 real-looking mails (bank alert, newsletter, thread with quotes, HTML-only) summarised to
  the actual content; a unit test checks the output contains the amount/date and not the address block.

**P3. Calendar and Google Meet**
- Step 1, no setup: `calendar.create_event` opens a prefilled Google Calendar event page (`action=TEMPLATE`, title,
  time, guests) and `meet.new` for an instant meeting; the user presses Save.
- Step 2, real API: Google Calendar API with `conferenceData.createRequest` creates the event and the Meet link in one
  call (`conferenceDataVersion=1` is required, and the link appears asynchronously, so re-fetch until it is there). Needs a Google OAuth client (installed-app flow, loopback redirect with PKCE, scope `calendar.events`), token
  stored encrypted with Windows DPAPI. The only third party is Google, the same one the mail already uses. Needs your
  decision and a Google Cloud OAuth client from you.
- Natural time parsing ("tomorrow 5", "Friday after lunch") with a confirmation line before inviting anyone.

**P4. Project playbook ("build me a web dashboard about me")**
One resumable state machine, each state interruptible and visible in the UI:
1. Intake: ask 3-4 short questions only for missing slots (purpose, sections, style, what personal data may be used; never
   read your files for it without asking).
2. Scaffold: create the folder inside the safe projects root (`core/jobs/safe_paths.py`).
3. Open the folder in VS Code.
4. Build: ask which engine (Flexie, opencode, Antigravity, Claude Code) once, then run it with the brief.
5. Review: run the verifier (`core/jobs/verifier.py`), summarise what was built and what failed.
6. Preview: open in the browser; ask for changes and loop back to 4.
State is saved to disk, so "continue the dashboard" works after a restart. Trigger is P1 understanding, not keywords.

**P5. Conversation quality**
- Open-question slot (generalise the mail draft and coding-agent pending state into one `PendingQuestion` object with
  expiry, owner and allowed answers).
- Short spoken answers, full text on screen; no "let me think" filler; no repeating the previous task after a stop (done).

## 5. Local quantized model (works offline)

Checked on this PC: Ryzen 5 7535HS, 15 GB RAM, RTX 3050 Laptop with 4 GB VRAM, 123 GB free on E:. Ollama is not installed.
`core/model_hub.py` already tries a local Ollama model first and goes to the cloud only on failure.

What the web research says (blogs and project docs, mixed quality, so everything below is a thing to TEST, not a promise):
- **Tool calling at 3-4B:** sources are thin. Phi-4-mini (3.8B, MIT licence, has a native tool template) is the most-cited
  small pick; Qwen3 8B is the common mainstream pick but needs about 8 GB at Q4, so it would spill into RAM on 4 GB VRAM.
  Gemma and Llama small models are rated weaker for tools in the older guides. Results change with the Ollama version
  and the template parser, so pin the Ollama version and the exact model tag.
- **Structured output:** Ollama accepts a JSON schema in `format`; use temperature 0 and validate with Pydantic. A 2026
  preprint warns that a schema guarantees valid SHAPE, not correct CONTENT, so measure wrong-but-valid answers too and
  compare prompt-only JSON against schema-constrained output before choosing.
- **Fine-tuning on 4 GB VRAM:** Unsloth's published minimum is about 3.5 GB for a 3B QLoRA, so 1-3B with a short sequence
  length and a small batch is plausible. I found no confirmed report of a 3050 4 GB laptop finishing a run, so treat it as
  unproven until a 1B smoke run succeeds. Export to GGUF (Q4_K_M) and load in Ollama is supported; the Modelfile `FROM`
  must name the same base model the adapter was trained on.
- **Offline speech:** faster-whisper (small or base, int8 on CPU) is the documented offline route on Windows. Real-time use
  depends on chunking and on this CPU; benchmark before switching. Your logs showed the current speech recognition is online.
- **Meet:** the Calendar API creates a Meet link when the event insert carries `conferenceData.createRequest` (type
  `hangoutsMeet`, unique `requestId`) AND `conferenceDataVersion=1`. The link is generated asynchronously, so re-fetch the
  event until `conferenceData.entryPoints` / `hangoutLink` appears.

Which job gets which model:

| Job | Model | Offline? |
|---|---|---|
| Decide intent, stop/yes/no, confidence (P1 stage 1) | Laya on CPU | yes |
| Fill the arguments (P1 stage 2) | local 1-4B, JSON schema, temperature 0; cloud model only when the local one is unsure | yes |
| Is this mail actionable (P2) | Laya on CPU, cleaned excerpt | yes |
| Mail summary (P2) | local 3-4B on the CLEANED body | yes, for mail already fetched |
| Chat, short answers | local 3B | yes |
| Plans with more than 3 steps, long summaries | cloud model if online, otherwise tell the user it is limited | no |
| Building projects | coding agents (they need their own model access) | no |
| Gmail fetch, Meet, web, news, YouTube | not possible offline by nature | no |

**Decision model: Laya is in, Jev is skipped.** Jev (TypeSafe AI) is proprietary and API-only, so it cannot run locally.
Laya (open weights, Apache-2.0 per its listings, ModernBERT-large, about 421M parameters, CPU, roughly 0.2-0.5 s per call,
512-1024 token context) answers closed questions about a text: yes/no, pick one of N, a score. Use it, if it measures well,
for: "is this a stop request", "which capability", "does this mail need action", and the confidence gate that decides
act-or-ask. It cannot extract free-form slots (recipient, time, topic) or plan, so a small generator model still fills slots.
It uses no VRAM, so the GPU stays free for the generator. Only download from the project's own Hugging Face page (several
look-alike repos exist, e.g. a "JEV-9B" upload cannot be the real Jev), and record the SHA-256. Newer than six months and
with no public numbers for assistant commands, so it must pass the same bake-off targets below.

**Model bake-off before any commitment (P1a, half a day):** install Ollama, pull 3 generator candidates (Phi-4-mini, a Qwen small
model, Llama 3.2 3B) plus Laya as the CPU decision gate, run the 60-phrase set plus 20 tool-argument cases, record valid-JSON rate, correct-capability rate,
wrong-but-valid rate and seconds per call on this PC. Pick the winner on numbers. Fine-tune (QLoRA on the router task only)
ONLY if the best base model misses the targets below.

Targets to ship local understanding: correct capability >= 92% on the paraphrase set, wrong-but-valid <= 3%, median latency
<= 1.5 s, and zero crashes in a 200-command soak run.

## 6. How we make it work without surprises

I cannot promise zero bugs. What makes the rollout safe:
1. **Shadow mode first.** For a week the new understanding runs beside the regex router and only LOGS where they disagree.
   Nothing changes for the user. The disagreement log becomes the training and test data.
2. **Feature flags with instant rollback:** `FLEXIE_UNDERSTAND=off|shadow|on`, `FLEXIE_LOCAL_MODEL=<tag>`. Off = today's behaviour.
3. **Confidence gate:** below the threshold, ask one question instead of guessing. Irreversible actions (send, delete, invite
   people) are always staged and confirmed.
4. **Regex stays** for exact commands and when nothing local or online is available. Offline never regresses below today.
5. **Hard limits:** per-step and per-plan time, max steps, loop detector, and the stop command checked at every step.
6. **Tests before each phase ships:** the paraphrase set, mail fixtures, a fake-LLM CI run, a real-model nightly run, the
   200-command soak run, and the existing suite must stay green (the 5 `test_fix_llm` failures are your uncommitted
   `core/brain.py` / `core/llm_providers.py` work and need fixing first, or the model layer is built on a broken base).
7. **Supply chain:** pull models only from the official Ollama library or a Hugging Face repo you pick; prefer GGUF /
   safetensors (no pickle files); record the SHA-256 of each model file; Ollama listens on localhost only.

Revised order: P0, then fix the 5 `test_fix_llm` failures, then P1a bake-off, then P1 in shadow mode, then P2, P3, P4, P5.

## 7. Risks and decisions for you
- P1 sends your sentence (not files) to the LLM provider you already use; offline mode keeps working on regex only.
- A Google OAuth client is needed for the real Meet API (P3 step 2).
- The "Jarvis" persona wording is still in the system prompt; say if you want it removed.
- Laya: download only from its own Hugging Face page, verify the licence and record the SHA-256; a ModernBERT-based model
  most likely needs `torch` and `transformers` (UNVERIFIED, not checked), which would be a large install: check the
  package's real dependencies and size, and `pip-audit` it, before adding anything to `requirements.txt`.
- Rough effort: P0 0.5 day, fix `test_fix_llm` 0.5 day, P1a bake-off (incl. Laya spike) 1 day, P1 2-3 days, P2 1 day, P3 1-2 days, P4 2-3 days, P5 1 day.
