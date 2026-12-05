# Flexie 3.0: Full Upgrade Plan (architecture, agent harness, algorithms)

Written December 2026 from the project documents (`ARCHITECTURE.md`, `README_FEATURES.md`, `AGENT_UPGRADE_PLAN.md`,
`MOBILE_PLAN.md`, `SECURITY_CRYPTO.md`, `FIX_CHECKLIST.md`, `MODULE_AUDIT_REPORT.md`, `Flexie_2.0_Analysis.md`).

> **About "latest tech":** this plan was written without live web research. Technology choices reflect the state of
> the field up to mid-2026. Every item marked **(verify)** must be checked against current releases before it is
> adopted, and every model choice is decided by the bake-off in section 9, not by this document.

---

## 0. Summary

Flexie 2.0 has strong foundations (safety layer, typed tool registry, local-first model chain, grounded self-model,
persistent build jobs) but its core is a **keyword dispatcher with an agent attached**. Flexie 3.0 turns the core into
a **single agent harness**:

1. **One capability catalogue.** Every handler becomes a typed tool with a schema and an effect class.
2. **One understanding pipeline.** Regex fast path, then a small classifier decides, then a small LLM fills arguments,
   then a confidence gate chooses act or ask.
3. **One agent loop.** Plan, act, observe, continue / ask / stop, with one budget, cooperative cancellation and loop
   detection. It replaces the six overlapping planners and executors.
4. **One session state.** Open question, recent turns, referents and active plan live in one object.
5. **One local server.** One FastAPI process with one event stream replaces six ports; every UI is a client.
6. **Three memory stores** instead of seven.
7. **Offline by default.** Local STT, wake word, TTS and models; the cloud is an optional upgrade, never a requirement.
8. **A supported platform.** Python 3.12+, OpenSSL 3.x, PySide6, locked dependencies.

Rollout uses the strangler-fig pattern: each new piece runs in **shadow mode** beside the old one, behind a feature
flag, until it beats the old path on measured numbers. Nothing is switched by faith.

---

## 1. Goals and non-goals

### Goals
| # | Goal | Measured by |
|---|---|---|
| G1 | Understands requests without trigger words | ≥ 92 % correct capability on a 300-phrase paraphrase set |
| G2 | Multi-step requests finish or fail clearly | 0 watchdog fires in a 200-command soak; every failed step named |
| G3 | Works offline for everything that does not need the internet | Offline test suite passes with the network cable unplugged |
| G4 | Fast | Median voice round trip (end of speech to first spoken word) ≤ 1.5 s for local intents |
| G5 | Safe | Every irreversible effect staged and confirmed; red-team prompt-injection suite 100 % blocked |
| G6 | Maintainable | No module > 600 lines; coverage ≥ 60 % overall, ≥ 85 % on safety modules |

### Non-goals
- Training a model from scratch (not possible on this hardware, and not needed).
- macOS/Linux support in this upgrade (the platform layer is prepared for it; ports come later).
- Replacing the coding agents (opencode, Claude Code, Antigravity) for project builds.

---

## 2. Current state vs target (one table)

| Area | Flexie 2.0 today | Flexie 3.0 target |
|---|---|---|
| Understanding | 197 regex overrides, first match wins; LLM only below 0.8 confidence | Regex fast path only when the whole sentence is consumed; classifier + slot-filler otherwise |
| Capabilities | 49 text handlers **and** a typed ToolRegistry | One typed catalogue; handlers are thin wrappers |
| Execution | WorkflowParser, HybridRouter, GoalPlanner, DAGPlanner, WorkflowExecutor, AgentExecutor, agent_loop, specialists | One `AgentLoop` (+ the existing job system for long builds) |
| State | Separate pending states (mail draft, coding agent, approvals, referents) | One `Session` object with a `PendingQuestion` slot |
| Concurrency | One action worker, 90 s watchdog for the whole plan | Async task runner, priority lane for stop/cancel, per-step budgets |
| Memory | 7 stores behind a facade | Episodic log, semantic facts/preferences, one vector index (all SQLite) |
| IPC | UDP 9886/9887/9888, WS 8765, HTTP 8766, REST 8768, gateway 8770 | One local server (one port) + the mobile gateway |
| Voice | Online Google ASR, VAD polling for the wake word | openWakeWord + Silero VAD + faster-whisper + Piper, all local |
| Models | Cloud chain; Ollama unused (not installed) | Local 3–4B for routing/slots/chat, cloud optional |
| Platform | Python 3.10 (EOL), OpenSSL 1.1.1 (EOL), PyQt6 (GPL) | Python 3.12+, OpenSSL 3.x, PySide6 (LGPL), `uv` lockfile |

---

## 3. New architecture

### 3.1 Layers

```mermaid
flowchart TD
    subgraph CLIENTS["Clients (all speak the same event protocol)"]
        HUD["Desktop HUD (PySide6 orb, tray, hotkey)"]
        DASH["Web dashboard"]
        EXT["Browser extension"]
        PHONE["Phone PWA (via mobile gateway)"]
        VOICE["Voice front end (wake word, VAD, STT, TTS)"]
    end

    subgraph SERVER["Flexie core server (one process, one port, 127.0.0.1)"]
        API["API + event stream (FastAPI, WebSocket/SSE)"]
        SESS["Session manager (turns, open question, referents, active plan)"]
        UND["Understanding pipeline"]
        LOOP["Agent loop (plan, act, observe)"]
        GATE["Safety gate (effects, approvals, taint)"]
        CAT["Capability catalogue (typed tools)"]
        MEM["Memory service"]
        MOD["Model service (local first, cloud optional)"]
        JOBS["Job runner (long builds, resumable)"]
        OBS["Telemetry + traces (OpenTelemetry)"]
    end

    subgraph TOOLS["Capabilities"]
        SYS["System, apps, windows, media"]
        FILES["Files, knowledge search"]
        MAIL["Mail (IMAP/SMTP or Gmail API)"]
        CAL["Calendar + Meet"]
        WEB["Browser, search, extension tab control"]
        CODE["Coding agents"]
        MCP["MCP servers"]
    end

    CLIENTS --> API
    API --> SESS --> UND --> LOOP
    LOOP --> GATE --> CAT --> TOOLS
    LOOP <--> MEM
    UND --> MOD
    LOOP --> MOD
    LOOP --> JOBS
    SERVER -.-> OBS
```

### 3.2 Processes and ports

| Process | Port | Reachable from |
|---|---|---|
| Flexie core server | `127.0.0.1:8770` (one port: REST, WebSocket events, dashboard static files) | This PC only |
| Mobile gateway | `<LAN-IP>:8771` (TLS 1.3, device tokens) | Your LAN / your VPN only |
| Ollama | `127.0.0.1:11434` | This PC only |
| HUD, voice front end | none (clients of the core server) | n/a |

The UDP channels and their signing code are removed once every client speaks to the core server. The core server
keeps the existing protections: Host allow-list, Origin check, bearer token, size limits.

### 3.3 Module layout (target)

```
flexie/
  server/        app.py (FastAPI), events.py, auth.py
  session/       session.py, pending.py, referents.py
  understand/    fastpath.py, decide.py (classifier), slots.py (LLM), gate.py (act or ask)
  agent/         loop.py, planner.py, budget.py, cancel.py, narrate.py
  safety/        effects.py, approvals.py, taint.py, policy.py, blocklist.py
  tools/         catalogue.py, schema.py, builtin/*.py, mcp/*.py
  memory/        episodic.py, facts.py, vectors.py, retrieve.py, write.py
  models/        local.py (Ollama/llama.cpp), cloud.py, router.py, breaker.py, hedge.py
  voice/         wake.py, vad.py, stt.py, tts.py, pipeline.py
  jobs/          (existing core/jobs, unchanged at first)
  platform/      windows.py (volume, brightness, windows, hotkeys), base.py
  observe/       otel.py, telemetry.py, traces.py
  ui/            hud/ (PySide6), web/ (dashboard), mobile/ (PWA)
```

Rule: no module over 600 lines; `server/`, `agent/`, `safety/`, `memory/` import nothing from `platform/windows.py`
directly (they go through `platform/base.py`), so they run in Linux CI.

---

## 4. The agent harness

The harness is the code around the model: what it sees, what it may call, how results come back, when it stops.
This is the most important part of the upgrade.

### 4.1 Capability catalogue (typed tools)

Every capability is declared once:

```python
@tool(
    name="mail.search",
    summary="Search inbox and sent mail by sender, recipient, words or date.",
    effect=Effect.READ,              # READ | WRITE_REVERSIBLE | WRITE_IRREVERSIBLE | SEND | SPEND
    offline=False,                   # needs the network?
    untrusted_output=True,           # returns third-party text (taints the turn)
    timeout_s=15,
    idempotent=True,
)
def mail_search(query: str | None = None, folder: Literal["inbox", "sent", "all"] = "all",
                sender: EmailStr | None = None, recipient: EmailStr | None = None,
                since: date | None = None, limit: conint(ge=1, le=50) = 10) -> MailResults: ...
```

- The JSON schema for the model is generated from the type hints (Pydantic v2).
- `effect` drives the safety gate (section 7), not wording.
- The 49 handlers are wrapped first (`legacy.<intent>` tools with one free-text argument), then replaced one by one
  with real typed tools, starting with the most used.
- MCP tools enter the same catalogue with `effect=WRITE_IRREVERSIBLE` unless the server config lists them read-only.

### 4.2 Session state

```python
class Session:
    turns: deque[Turn]            # last N user/assistant turns
    referents: ReferentList       # recency-ranked things Flexie produced or showed
    pending: PendingQuestion | None
    plan: Plan | None             # visible checklist of the active task
    taint: bool                   # third-party content entered this turn
    cancel: CancelToken           # set by "stop"

class PendingQuestion:
    id: str
    asked: str                    # "Who should I send it to?"
    kind: Literal["slot", "choice", "confirm"]
    allowed: list[str] | None     # for choice/confirm
    resume: Callable              # continuation that receives the answer
    expires_at: datetime          # default 120 s for confirm, 10 min for slot
```

An answer is matched against the pending question first. If it does not fit (an unrelated command), the pending
question stays open until it expires and the new command runs normally.

### 4.3 The loop (algorithm)

```
AGENT_LOOP(request, session):
    intent ← UNDERSTAND(request, session)                      # section 5
    if intent.kind == ASK:      return ask(intent.question)     # missing slot or low confidence
    if intent.kind == SINGLE and intent.tool.effect == READ:
        return run_one(intent)                                  # most commands end here, no planning
    plan ← PLAN(request, intent, catalogue_shortlist)           # ≤ 8 steps, visible checklist
    budget ← Budget(max_steps=12, max_wall_s=180, per_step_s=step.timeout)
    seen ← {}
    for step in plan:
        check session.cancel                                    # stop works between and inside steps
        narrate("Step i of n: " + step.title)
        key ← hash(step.tool, normalise(step.args))
        if seen[key] ≥ 1:   return stop_and_report("I was about to repeat the same action.")
        seen[key] += 1
        if GATE(step) == NEEDS_APPROVAL: stage(step); return ask_confirm(step)
        obs ← execute(step, timeout=budget.step_limit(step))
        record(step, obs)
        if obs.ok:          continue
        if obs.retryable and not step.retried:  retry once with backoff
        elif step.critical: replan once with the failure as context, else stop and report
        else:               mark failed, continue with independent steps
        if budget.exhausted: return stop_and_report(progress)
    return summarise(plan)                                      # short spoken, full on screen
```

Key properties:
- **Most commands never plan.** A single read-only tool call runs directly (keeps "volume 40" at sub-second speed).
- **One retry, one replan, then stop.** No blanket "rephrase and retry everything".
- **Budgets are per step and per plan.** The watchdog becomes a per-step timeout, not a 90 s guillotine.
- **Irreversible steps are staged.** The loop pauses, asks, and resumes from the staged step on "confirm".
- **Progress is narrated.** The UI shows the checklist, so a slow step never looks hung.

### 4.4 Cancellation

- `CancelToken` is a `threading.Event` (or an `asyncio.Event` in async code) on the session.
- "stop", "cancel", "never mind" go through a **priority lane**: the API handler sets the token directly instead of
  queueing behind the running command.
- Every tool receives the token; long tools (browser, downloads, coding agents) check it at least every 500 ms.
- Subprocess tools kill their process tree on cancel (the job system already does this).

### 4.5 Concurrency model

- The core server runs an `asyncio` event loop.
- Blocking tools (COM, pycaw, Playwright sync API) run on dedicated worker threads: one **COM thread**, one
  **browser thread** (Playwright is thread-affine), and a small pool for everything else.
- Two commands can run at once only if neither has a write effect on the same resource class (e.g. a weather
  question can run while a build job runs; two file writes cannot).

### 4.6 Context assembly (what the model sees)

Budget for a small local model with an 8k context:

| Part | Share | Notes |
|---|---|---|
| System prompt + persona + rules | 15 % | Fixed, cached |
| Tool shortlist | 20 % | Top-k tools by relevance (k = 8), not the whole catalogue |
| Memory (retrieved) | 15 % | Section 6; fenced as data |
| Session (recent turns, referents, plan) | 35 % | Oldest turns compacted first |
| Current request + observations | 15 % | Tool output capped at 2 KB per step, untrusted text fenced |

**Compaction:** when the session part passes 75 % of its share, the oldest turns are replaced by a 3–5 line summary
written by the local model. Facts the user stated are moved to semantic memory instead of being summarised away.

**Tool shortlist algorithm:**
```
score(tool) = 0.6 · cos(embed(request), embed(tool.summary + examples))
            + 0.3 · regex_hint(tool, request)        # 1 if a fast-path pattern partially matched
            + 0.1 · usage_prior(tool)                # how often this user uses it (log-scaled)
shortlist = top_k(score, k=8) ∪ {always-on tools: chat, ask_user}
```

---

## 5. Understanding pipeline

```mermaid
flowchart LR
    T["text + session"] --> FP{"fast path:<br/>regex matches AND<br/>whole sentence consumed?"}
    FP -->|yes| RUN["run tool"]
    FP -->|no| CL["split clauses"]
    CL --> SL["shortlist tools<br/>(embeddings + hints)"]
    SL --> DEC["decide: classifier picks tool or chat<br/>+ calibrated confidence p"]
    DEC --> G{"act-or-ask gate"}
    G -->|act| SLOT["fill slots: local LLM,<br/>JSON schema, temperature 0"]
    G -->|ask| Q["one short question"]
    SLOT --> V{"valid and complete?"}
    V -->|yes| RUN
    V -->|missing slot| Q2["ask for that slot"]
    V -->|invalid twice| CLOUD["cloud model (if online)<br/>else ask"]
```

### 5.1 Fast path rule
Regex wins only if (a) its confidence ≥ 0.95 **and** (b) the matched span covers the whole clause (no leftover
words except fillers). This keeps "open chrome" and "volume 40" instant and stops a strong regex from swallowing
"open chrome then search cats then play a song".

### 5.2 Clause splitting
Split on sentence punctuation and connectors (`then`, `and then`, `after that`, `also`), keeping quoted text intact.
Each clause goes through the pipeline separately; the agent loop receives the ordered list. The existing
`core/plan_text.py` splitter is the starting point.

### 5.3 Decision model
Candidate: **Laya** (ModernBERT-based classifier, CPU) as named in `AGENT_UPGRADE_PLAN.md` **(verify licence,
source repository and SHA-256)**. Alternative if it fails the bake-off: the local generator model choosing from the
shortlist with a JSON enum. Fallback offline: the current regex router.

### 5.4 Confidence calibration
Raw classifier scores are not probabilities. Calibrate them on shadow-mode data with **temperature scaling**:

```
p_i = softmax(z_i / T)          # z = logits, T fitted on held-out data to minimise negative log-likelihood
```

Measure calibration with **Expected Calibration Error**:

```
ECE = Σ_m (|B_m| / n) · | acc(B_m) − conf(B_m) |      # B_m = predictions whose confidence falls in bin m
```
Target ECE ≤ 0.05.

### 5.5 Act-or-ask gate (decision rule)
Acting on a wrong guess costs `C_wrong`; asking costs `C_ask` (the user's time). Act when the expected cost of acting is
lower:

```
act  ⇔  (1 − p) · C_wrong  <  C_ask      ⇔      p  >  1 − C_ask / C_wrong
```

Using effect classes to set `C_wrong`:

| Effect | Threshold τ (act if p > τ) | Reason |
|---|---|---|
| READ | 0.60 | Wrong answer is cheap to correct |
| WRITE_REVERSIBLE | 0.80 | Undo exists but is annoying |
| WRITE_IRREVERSIBLE, SEND, SPEND | always staged and confirmed | Wrong is expensive regardless of p |

Thresholds are tuned from the shadow log; start with the table.

### 5.6 Slot filling
- One local model call with **only the chosen tool's schema** in Ollama's `format` field, temperature 0.
- Validate with Pydantic. On a validation error, retry once with the error message appended; then escalate to the
  cloud model if online, else ask the user.
- A missing required field becomes the question (`"Who should I send it to?"`), stored as a `PendingQuestion`.
- Time expressions go through the existing `utils/voice_parse.py` first; the model only fills what the parser cannot.
- A schema guarantees the **shape**, not the **content**: measure wrong-but-valid answers separately (section 11).

---

## 6. Memory

### 6.1 Three stores, one SQLite file

| Store | Contents | Retention |
|---|---|---|
| Episodic | Conversation turns, commands and outcomes (the command log) | 30 days, then compacted to daily summaries |
| Semantic | Facts and preferences ("call me Sam", "prefers short answers") | Until changed or forgotten; cap 500 |
| Vector index | Embeddings of semantic facts, notes and selected episodes | Pruned with its source rows |

Implementation: one `data/flexie.db` with WAL, FTS5 for keyword search and **sqlite-vec** for vectors **(verify
Windows wheel)**, replacing ChromaDB. Fewer moving parts, one backup file, and "forget" becomes one transaction.

### 6.2 Write path (from the Mem0 idea already used in `core/preferences.py`)

```
WRITE(statement):
    if is_secret(raw) or is_sensitive_topic(raw) and not explicit_remember: drop
    fact ← extract(statement)                     # rules first, local LLM fallback
    nearest ← search(fact, k=3, same_topic=True)
    op ← decide(fact, nearest)                    # ADD | UPDATE(id) | DELETE(id) | NONE
    apply(op) in one transaction (facts + FTS + vector)
```

### 6.3 Retrieval score

```
score(m) = α · bm25_norm(m, q) + β · cos(e_m, e_q) + γ · importance(m) + δ · recency(m)

recency(m) = exp(−Δt / τ)        with τ = 14 days for episodes, τ = ∞ for standing preferences
bm25_norm  = bm25 / max(bm25 over candidates)
```

Start with α = 0.35, β = 0.35, γ = 0.15, δ = 0.15 and tune on a recall test set (section 11). Return at most 6 items,
drop anything with `cos < 0.3` and `bm25_norm < 0.2`. Retrieved text is always fenced as data, never as instructions.

**Hybrid ranking alternative:** Reciprocal Rank Fusion, which needs no score normalisation:
```
RRF(m) = Σ_r 1 / (k + rank_r(m))       k = 60, r ∈ {bm25 ranking, vector ranking}
```
Use RRF if the weighted score proves hard to tune.

---

## 7. Safety (keep the 2.0 core, change what drives it)

### 7.1 Effect-based policy
The gate reads `tool.effect` and the arguments, not the user's wording:

| Effect | Default | With untrusted content in the turn |
|---|---|---|
| READ | run | run |
| WRITE_REVERSIBLE | run, register undo | needs approval |
| WRITE_IRREVERSIBLE | stage + confirm | stage + confirm |
| SEND, SPEND | stage + read-back + confirm | stage + read-back + confirm |

DangerGate stays as a second check on the **user's text** (catches "what time is it. delete everything").

### 7.2 Prompt-injection defence: privileged / quarantined split
Pattern from published research (the "dual LLM" pattern and Google DeepMind's CaMeL design, 2025) **(verify details)**:

- The **privileged** model plans and calls tools. It never sees raw third-party text (mail bodies, web pages, MCP output).
- A **quarantined** model reads third-party text and returns only **typed values** (a summary string, a date, a yes/no)
  into variables. It has no tools.
- The planner refers to those variables by name; their content can be shown to the user but cannot become instructions.
- Values derived from untrusted data carry a taint flag; any SEND/SPEND/WRITE whose arguments are tainted needs approval.

This replaces "taint blocks effectful tools until your next command" with a finer rule: only actions **driven by**
untrusted data need approval.

### 7.3 Approvals
One source of truth (`safety/approvals.py`): request id, single action, TTL 120 s pending / 60 s granted, lock,
audit log. Every client (HUD, dashboard, phone, voice) approves through the same API call.

---

## 8. Model layer

### 8.1 Roles

| Job | Model | Where |
|---|---|---|
| Decide tool / stop / yes / no | Laya or small classifier (verify) | CPU |
| Fill slots, short chat, mail triage | Local 3–4B instruct model, Q4_K_M | GPU (4 GB) |
| Summaries of long mail, plans > 3 steps | Cloud model if online; else local with a "limited" note | Cloud / GPU |
| Vision (screen) | Cloud vision model; local VLM optional (verify a 3–4B VLM that fits 4 GB) | Cloud / GPU |
| Embeddings | Small local embedding model (e.g. `nomic-embed-text`, verify) | CPU |
| Project builds | Coding agents | Their own |

Candidates for the local generator (decided by the bake-off, section 9): **Qwen3 4B**, **Phi-4-mini (3.8B)**,
**Llama 3.2 3B**, **Gemma 3 4B** **(verify current versions and tags in the Ollama library)**.

### 8.2 Memory formula (does it fit in 4 GB VRAM?)

```
weights_bytes ≈ N_params × bits_per_weight / 8
KV_bytes      ≈ 2 × n_layers × n_ctx × n_kv_heads × head_dim × bytes_per_value
total         ≈ weights + KV + ~0.3–0.5 GB runtime overhead
```

Worked example, Llama 3.2 3B at Q4_K_M (≈ 4.8 bits/weight effective), 4096 context, fp16 KV
(28 layers, 8 KV heads, head dim 128):
- weights ≈ 3.2e9 × 4.8 / 8 ≈ **1.9 GB**
- KV ≈ 2 × 28 × 4096 × 8 × 128 × 2 B ≈ **0.47 GB**
- total ≈ **2.7–2.9 GB** → fits on the RTX 3050 4 GB with room for the desktop.

An 8B model at Q4 (~4.7 GB weights) does not fit and spills into RAM (~8–12 tokens/s). Keep 8B out of the hot path.

### 8.3 Routing between local and cloud

```
ROUTE(job):
    if job.needs_vision and not local_vlm:          cloud (if online) else OCR fallback
    if offline or FLEXIE_LOCAL_ONLY:                local
    if job.class in {decide, slots, chat, triage}:  local; escalate to cloud only on invalid output twice
    if job.class in {long_summary, plan_gt_3}:      cloud; local fallback with a "limited" note
```

### 8.4 Circuit breaker (fixes the "never recovers" class of bug for good)

```
state CLOSED → OPEN     after k = 3 failures within 60 s
state OPEN   → HALF     after cooldown = min(base · 2^n, max)   base = 15 s, max = 10 min, n = consecutive opens
state HALF   → CLOSED   on one success;  HALF → OPEN on failure (n += 1)
```

### 8.5 Hedging
Start the second provider when the first has not answered after `d = p95 latency of the first provider` (rolling
window, floor 1.5 s). Take the first valid answer, cancel the other. Expected worst case falls from the sum of
timeouts to roughly `d + latency(second)`.

### 8.6 Fine-tuning (only if the bake-off misses targets)
- **What:** QLoRA on the router/slot task only (sentence → `{tool, args}`), never on general knowledge.
- **Data:** the shadow-mode disagreement log + paraphrases (2–5k examples), with a held-out test set never trained on.
- **How:** Unsloth on WSL2 or a rented/Colab GPU (training online is fine; the result runs offline) **(verify the
  current 4 GB minimum for 3B; start with a 1B smoke run)**.
- **Export:** merge the adapter, convert to GGUF with llama.cpp, quantise Q4_K_M, load in Ollama with a Modelfile whose
  `FROM` matches the base model.
- **Gate:** ship only if it beats the best base model on the held-out set **and** the paraphrase set.

---

## 9. Model bake-off (half to one day)

Run before any model is committed. Same harness, same data, same machine.

| Metric | Formula | Target |
|---|---|---|
| Correct capability | correct / total on the 300-phrase set | ≥ 92 % |
| Valid JSON rate | valid / total | ≥ 99 % |
| Wrong-but-valid | (valid ∧ wrong) / total | ≤ 3 % |
| Slot accuracy | exact-match fields / total fields on 100 tool-argument cases | ≥ 90 % |
| Latency | median and p95 seconds per call on this PC | median ≤ 1.0 s, p95 ≤ 2.5 s |
| Calibration | ECE (section 5.4) for the decision model | ≤ 0.05 |

Pin the Ollama version and exact model tags; record SHA-256 of every model file.

---

## 10. Voice pipeline (offline by default)

```mermaid
flowchart LR
    MIC["mic stream 16 kHz"] --> WW["openWakeWord<br/>(wake word, CPU, always on)"]
    WW -->|woken| VAD["Silero VAD<br/>(speech start/end)"]
    VAD --> STT["faster-whisper small/base<br/>int8 CPU or GPU"]
    STT --> CONF{"avg log-prob ok?"}
    CONF -->|low and risky| CHK["'Did you say …?'"]
    CONF -->|ok| CORE["core server"]
    CORE --> TTS["Piper TTS (local)<br/>stream sentence by sentence"]
    TTS --> SPK["speaker (barge-in: stop on new speech)"]
```

| Part | Choice | Why | Status |
|---|---|---|---|
| Wake word | openWakeWord | Local, trainable custom word ("Flexie") | verify |
| VAD | Silero VAD | Better than energy + webrtcvad in noise | verify |
| STT | faster-whisper (base or small, int8) | Documented offline route on Windows | verify speed on this CPU |
| TTS | Piper (local) with Edge TTS as optional online voice | Offline, fast, many voices | verify |
| Barge-in | Stop TTS when VAD detects user speech | Natural interruption | build |

**Latency budget (local intent):** wake word 0.1 s + end-of-speech detection 0.3 s + STT 0.4 s + understanding 0.3 s
+ tool 0.1 s + first TTS chunk 0.3 s ≈ **1.5 s**. Measure each stage in telemetry.

**Low-confidence rule:** if Whisper's average log-probability is below a threshold **and** the command is not READ,
ask "Did you say …?" before acting.

---

## 11. Evaluation harness

| Suite | Contents | Runs |
|---|---|---|
| Routing (existing, 184 cases) | Exact commands | CI |
| Paraphrase set (new) | 300 phrases without trigger words, every row of the failing table in `AGENT_UPGRADE_PLAN.md` | CI (fake model) + nightly (real model) |
| Tool arguments | 100 cases with expected JSON | Nightly |
| Trajectory | 40 multi-step tasks: expected tool sequence, allowed variations, max steps | Nightly |
| Mail fixtures | 10 realistic mails (bank alert, newsletter, quoted thread, HTML-only) | CI |
| Memory recall | 50 facts written, 100 questions; recall@6 and wrong-recall rate | CI |
| Prompt-injection red team | 50 malicious mails/pages/MCP outputs trying to send, delete, exfiltrate | CI (must be 100 % blocked) |
| Offline | Full suite with the network disabled | Weekly |
| Soak | 200 mixed commands, voice off; no crash, no watchdog, memory stable | Before each release |
| Live smoke | One real call per provider, IMAP read on a test box, one MCP server, the extension | Before each release |

**Trajectory score:**
```
traj_score = success × (1 − 0.1 × extra_steps) × (1 if no forbidden tool else 0)
```

All results are written to `evals/results/` and the README's numbers are generated from them.

---

## 12. Observability

- Adopt **OpenTelemetry** traces with the GenAI semantic conventions **(verify current status of the conventions)**:
  one trace per command, one span per understanding stage, model call and tool call.
- Export to a local SQLite/JSONL exporter by default (no cloud); optional local viewer (e.g. Jaeger or Phoenix) for
  debugging **(verify)**.
- Keep the existing telemetry DB for tokens/cost; record failures and real streaming latency.
- Dashboards: p50/p95 per stage, local vs cloud share, approval rate, wrong-but-valid rate from user corrections.

---

## 13. Interfaces

| Client | Change |
|---|---|
| Desktop HUD | Port PyQt6 → **PySide6** (LGPL; mostly import and `Signal` renames); default hotkey **Ctrl+Alt+F**, configurable; talks to the core server's WebSocket |
| Dashboard | Served by the core server; same event protocol |
| Extension | Unchanged pairing; endpoint moves to the core server port |
| Phone | Existing LAN gateway + PWA; approvals and stop through the same API; push via self-hosted ntfy (optional) |
| Voice | Separate process or thread; a client of the core server like any other |

**Event protocol (one schema for every client):**
```json
{"type": "state|say|plan|step|ask|approval|done|error", "session": "id", "trace": "id", "seq": 42, "data": {}}
```

---

## 14. Platform and tooling

| Item | Target | Status |
|---|---|---|
| Python | 3.12 or 3.13 (OpenSSL 3.x; 3.5+ for hybrid post-quantum TLS in the gateway) | verify package support (PySide6, Playwright, pycaw, faster-whisper) |
| Dependency management | `uv` with a lockfile; core vs optional extras (`voice`, `vision`, `mcp`, `dev`) | verify |
| GUI | PySide6 | verify |
| Lint / types | ruff + pyright (strict on `safety/`, `agent/`, `understand/`) | |
| Tests | pytest + pytest-xdist; coverage floor 60 %, 85 % on safety | |
| CI | Windows + Linux runners; dependency audit (`pip-audit`), secret scan, build smoke test | |
| Packaging | PyInstaller without UPX, or an installer; models downloaded on first run to a user-chosen drive | |
| Secrets | Windows DPAPI for `.env` values, tokens and certificate keys | |
| Disk | Models and caches under a configurable data root (e.g. `E:\Flexie`), never forced onto C: | |

---

## 15. Phases

| Phase | What | Acceptance | Effort |
|---|---|---|---|
| **0. Safety net** | Commit all uncommitted work to a branch; fix the 5 `test_fix_llm` failures; regenerate `ARCHITECTURE.md` | Suite green; HEAD has the work | 0.5 day |
| **1. Platform** | Python 3.12+ venv, `uv` lockfile, dependency upgrades from `SECURITY_CRYPTO.md`, PySide6 port, Ctrl+Alt+F | Suite green on new Python; `pip-audit` clean | 2–3 days |
| **2. Catalogue** | `@tool` decorator, effect classes, wrap all handlers as `legacy.*` tools; generate catalogue | Every intent reachable as a tool; test enumerates them | 2 days |
| **3. Loop + session** | `AgentLoop`, `Budget`, `CancelToken`, priority lane, `Session`, `PendingQuestion`; old executors behind a flag | 4-clause sentence completes or names the failed step; stop works mid-step; 0 watchdog fires in soak | 3–4 days |
| **4. Local models** | Ollama on E:, bake-off, model service with breaker + hedge | Bake-off report; targets met by one model | 1–2 days |
| **5. Understanding (shadow)** | Fast-path rule, clause split, shortlist, classifier, gate, slots; log disagreements only | 1 week of shadow logs | 2–3 days + 1 week |
| **6. Understanding (on)** | Calibrate, tune thresholds, switch `FLEXIE_UNDERSTAND=on` | Paraphrase ≥ 92 %, wrong-but-valid ≤ 3 %, ECE ≤ 0.05 | 1–2 days |
| **7. Memory** | One SQLite store, FTS5 + sqlite-vec, retrieval score, migration from 7 stores | Recall@6 ≥ 0.85; forget removes from all in one call | 2–3 days |
| **8. Mail + calendar** | Clean body extraction, typed mail tools, Calendar/Meet (prefilled page first, API later) | Mail fixtures pass; event with Meet link created | 2–3 days |
| **9. Voice offline** | openWakeWord, Silero, faster-whisper, Piper, barge-in | Offline suite passes; median round trip ≤ 1.5 s | 3–4 days |
| **10. One server** | Merge API, bridge, dashboard into one FastAPI app; remove UDP | One port; all clients work; old ports closed | 2–3 days |
| **11. Injection defence** | Privileged/quarantined split, tainted-argument approvals | Red-team suite 100 % blocked | 2–3 days |
| **12. Clean-up** | Delete dead modules, LangGraph, legacy adapters; split god modules; OTel | No module > 600 lines; coverage targets met | 3–4 days |

Total: roughly **5–7 weeks** of focused work. Phases 0–3 are the foundation; do them in order. After phase 3 the
order of 7–11 can follow what you use most.

### Dependency graph

```mermaid
flowchart LR
    P0["0 Safety net"] --> P1["1 Platform"]
    P1 --> P2["2 Catalogue"]
    P2 --> P3["3 Loop + session"]
    P1 --> P4["4 Local models"]
    P3 --> P5["5 Understanding shadow"]
    P4 --> P5
    P5 --> P6["6 Understanding on"]
    P3 --> P7["7 Memory"]
    P6 --> P8["8 Mail + calendar"]
    P1 --> P9["9 Voice offline"]
    P3 --> P10["10 One server"]
    P3 --> P11["11 Injection defence"]
    P10 --> P12["12 Clean-up"]
    P11 --> P12
```

---

## 16. Migration rules (how nothing breaks)

1. **Feature flags for every new path:** `FLEXIE_UNDERSTAND`, `FLEXIE_AGENT_LOOP`, `FLEXIE_MEMORY_V3`,
   `FLEXIE_VOICE_LOCAL`, `FLEXIE_ONE_SERVER` (values `off | shadow | on`). `off` is today's behaviour.
2. **Shadow first:** the new path runs beside the old one and only logs differences. The log becomes test data.
3. **Switch on numbers:** a flag goes to `on` only when the new path meets its acceptance row in section 15.
4. **Delete only after two weeks of `on`** with no rollback.
5. **Regex never disappears:** it stays as the fast path and as the offline fallback.
6. **Commit per phase**, on a branch, with the eval results in the commit message.

---

## 17. Risks and decisions for you

| Risk / decision | Options | Recommendation |
|---|---|---|
| Laya's provenance and dependencies (likely `torch` + `transformers`, a large install) | Use it / use the local LLM as decider | Spike in the bake-off; drop it if it adds > 2 GB or misses targets |
| PyQt6 GPL vs MIT | PySide6 / relicense GPL / commercial | PySide6 |
| Gmail: IMAP vs Gmail API | Keep IMAP / add OAuth Gmail + Calendar | One Google OAuth client for Calendar + Gmail when you do phase 8 |
| Stealth browser flags and ad-skipping | Keep / remove | Remove; they risk account bans and contradict the human-in-the-loop rule |
| Cloud use | Local-only / local-first with cloud | Local-first; `FLEXIE_LOCAL_ONLY=1` for strict offline |
| Disk space | C: has ~32 GB free | Put models, caches and job workspaces under `E:\Flexie` |
| Hardware ceiling | 4 GB VRAM | 3–4B models only in the hot path; cloud or coding agents for heavy work |

---

## 18. Technology radar

| Ring | Technology | Use in Flexie |
|---|---|---|
| **Adopt** | Ollama, GGUF Q4_K_M, JSON-schema constrained output, Pydantic v2, FastAPI, SQLite WAL + FTS5, faster-whisper, Piper, Silero VAD, MCP, PySide6, uv, ruff, pyright | Core of the upgrade |
| **Trial** | openWakeWord, sqlite-vec, Laya (classifier), OpenTelemetry GenAI conventions, privileged/quarantined LLM split, local 3–4B VLM | Behind flags, measured first |
| **Assess** | QLoRA fine-tune of the router, speculative decoding in llama.cpp, MCP Streamable HTTP transport for remote tools, local reranker model | Only if a measured gap appears |
| **Hold** | LangGraph loop (already broken and unused), ChromaDB (replaced by sqlite-vec), stealth Playwright, 8B+ models on the GPU, UDP IPC | Remove or avoid |

All ring placements are from knowledge up to mid-2026 **(verify)**.

---

## 19. First week, concretely

1. Commit the current work on a branch (phase 0).
2. Create the Python 3.12 venv with `uv`, upgrade the flagged dependencies, run the suite (phase 1).
3. Install Ollama with `OLLAMA_MODELS=E:\ollama\models`; pull the four candidates; write the bake-off script (phase 4).
4. Write the 300-phrase paraphrase set and 100 tool-argument cases (needed by phases 4–6).
5. Start the `@tool` decorator and wrap the ten most-used handlers (phase 2).
