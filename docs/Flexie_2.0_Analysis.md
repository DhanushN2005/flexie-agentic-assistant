# Flexie 2.0: Project Analysis: Problems, Risks and Solutions

**Sources reviewed:** `README.md`, `docs/README.md` (index), `docs/README_FEATURES.md`, `docs/ARCHITECTURE.md` (generated from code: 236 modules, 497 import edges).
**Not reviewed:** the source code itself, `FIX_CHECKLIST.md`, `MODULE_AUDIT_REPORT.md`, `BENCHMARK_REPORT.md`.
**Method:** This review cross-checks the documents against each other and against the import graph in `ARCHITECTURE.md`. Findings marked **(verify)** come from static analysis and need confirming in the running code, because the project uses lazy and by-name loading (`utils/lazy.py`, dynamic handler loading) that an import scan cannot see.

---

## 1. Executive summary

Flexie 2.0 is an ambitious, well-documented, Windows-native agentic assistant. Its strongest area is **safety engineering**: per-clause risk detection, one-shot approval grants, a file path jail, capability policies, untrusted-content taint, signed local IPC, and secret scrubbing. That work is above the level of most hobby agent projects.

Its main weaknesses are:

1. **Unproven real-world behaviour.** The 2,119 tests rely on fakes for every external integration (voice, live LLMs, email, MCP, Docker, the extension), and the CI coverage floor is only **36%**.
2. **Possible gap between the docs and the wiring.** Several modules that the docs present as core (Model Hub, trace collector, scoped tool registry) are imported by nothing **(verify)**.
3. **Legal and terms-of-service exposure.** There is a PyQt6 GPL conflict with the MIT license, and features exist for bot-detection evasion and YouTube ad-skipping.
4. **Weak voice front end.** It depends on online Google ASR, and noisy audio is dropped silently.
5. **Maintainability load.** Some files are very large (`interface/ui.py` is 2,453 lines and `core/orchestrator.py` is 1,563), there are legacy shims and leftover code, and the documentation is drifting from the code.
6. **Marketing claims that overstate the reality**: "zero-config," "30+ free plugins," and "data stays on your machine."

---

## 2. Severity overview

| # | Problem | Area | Severity | Effort to fix |
|---|---|---|---|---|
| P1 | Core modules possibly not wired in (Model Hub, traces, scoped registry) | Architecture | 🔴 High | Low to Medium |
| P2 | Real integrations never tested live; coverage floor 36% | Quality | 🔴 High | Medium |
| P3 | PyQt6 (GPL v3) inside an MIT project | Legal | 🔴 High | Medium |
| P4 | Bot-detection evasion and YouTube ad-skipping | Legal / ethics | 🔴 High | Low |
| P5 | Speech recognition is fragile, with no offline fallback by default | Voice / UX | 🟠 Medium-High | Medium |
| P6 | Privacy claims vs. cloud LLM calls; cookies stored on disk | Privacy | 🟠 Medium-High | Low |
| P7 | Global Ctrl+F hijack | UX | 🟠 Medium | Low |
| P8 | Six fixed localhost ports | Reliability | 🟠 Medium | Low to Medium |
| P9 | Single action-worker thread | Performance | 🟠 Medium | Medium |
| P10 | Very large "god" modules | Maintainability | 🟠 Medium | High |
| P11 | Dead code and legacy shims; agent_loop removal is risky | Maintainability | 🟡 Medium-Low | Low |
| P12 | Inconsistent approval TTLs between layers | Safety | 🟡 Medium-Low | Low |
| P13 | Vision depends on a single provider (Gemini) | Resilience | 🟡 Medium-Low | Low |
| P14 | Fragile web automation (CSS selectors) | Reliability | 🟡 Medium-Low | Medium |
| P15 | Unbounded workspace growth, verbose logs | Operations | 🟡 Low | Low |
| P16 | Windows-only | Reach | 🟡 Low (by design) | High |
| P17 | Docs drift and contradictory claims | Documentation | 🟡 Low-Medium | Low |
| P18 | Heavy, optional-dependency setup that degrades silently | Onboarding | 🟡 Medium | Low |

---

## 3. Detailed findings

### P1: Core modules possibly not wired in (verify)

**Evidence.** `ARCHITECTURE.md`, under "Modules nothing imports," lists:

| Module | Size | What the docs claim it does |
|---|---|---|
| `core/model_hub.py` | 531 lines | "Hybrid Router + Model Hub" is a pipeline stage for every command; Phase 5 (task-based routing, cheap-first cascade) is marked ✓ |
| `core/traces/collector.py` | 153 lines | Command traces stored in `data/traces.db` |
| `core/traces/analyzer.py` | n/a | Trace aggregation |
| `core/agents/scoped.py` | 63 lines | "Scoped registries for specialists," which is part of the safety story |
| `core/agents/tool_using.py` | 177 lines | Multi-turn tool-calling loop |
| `core/inference/registry.py`, `hardware.py`, `cloud.py` | n/a | Local-first engine resolution |

The `handle_command` flow diagram also does not show Model Hub at all. It routes through NL override, cache, IntentRouter and learned routes, then WorkflowParser, GoalPlanner or dispatch.

**Impact.** If these modules really are unused, an advertised phase is not active. Cost-aware routing doesn't happen, and specialist agents may run with broader tool access than the docs promise. That last point is a **safety-claim gap**, not just dead code.

**Solution.**
1. Confirm at runtime: add a log line or counter on first use of each module, run a session, and check the result. Alternatively, run `python -X importtime main.py` or a coverage run during a scripted session.
2. Search the code for string-based loads (`importlib`, `lazy("core.model_hub")`, and so on).
3. For each module, either **wire it in** with a test proving the path is taken, or **delete it** and correct the README and roadmap.
4. Add a CI check: "no module in `core/` is unreachable unless it is on an allow-list."

---

### P2: Real-world behaviour unproven; low coverage floor

**Evidence.**
- README *Limitations*: "Nothing in this repository has been tested against live voice input, a real model session, the browser extension, a real IMAP server, Docker or MCP servers… covered by fakes only."
- The Qt HUD visuals, the Ctrl+F hotkey, the tray menu, the dashboard modals and camera hand tracking have never been checked by eye.
- The CI coverage floor is **36%** (`ARCHITECTURE.md` §2.14).
- The test-file count differs between documents (72 in the README, 70 in the CI diagram).

**Impact.** The headline test number gives false confidence. The riskiest paths (voice to action, real LLM output parsing, email sending, MCP tool output) are exactly the untested ones.

**Solution.**
1. **A smoke suite against real services**, kept separate from CI and run nightly or before release. It should cover one real Groq call, one real Gemini vision call, one IMAP read on a test mailbox, one MCP filesystem server, one Docker `python.exec`, and the extension against a running API.
2. **Recorded-audio tests.** Run 30–50 WAV files (quiet, noisy and accented) through the real ASR to measure the wake-word and intent accuracy rate.
3. **UI automation.** Use Playwright for the dashboard (modals, Orb tab), and `pytest-qt` for the HUD.
4. **Raise the coverage floor** step by step (36% → 50% → 65%), and require 80% or more on safety modules such as `controller`, `danger_gate`, `permission_system`, `path_jail` and `tool_registry`.
5. Make the docs read the test count from CI output instead of hard-coding it.

---

### P3: PyQt6 GPL v3 conflict with the MIT license

**Evidence.** Stated openly in the README license section and in the features doc.

**Impact.** Anyone distributing Flexie (binaries, or arguably even source plus a dependency bundle) may be bound by the GPL's copyleft. This blocks commercial or proprietary use, which contradicts the MIT promise.

**Solution (pick one).**
| Option | Pros | Cons |
|---|---|---|
| **Switch to PySide6** (Qt for Python, LGPL) | Nearly the same API; usually a mechanical port | LGPL obligations remain, though they are lighter |
| Relicense the project as GPL v3 | No code change | Changes what users may do with it |
| Buy a commercial PyQt license | No code change | Cost; still awkward for an open-source project |
| Move the HUD to the web dashboard or a Tauri shell | Removes Qt entirely | Bigger rewrite; the user already reverted one attempt |

**Recommendation:** port to **PySide6**. In most codebases the change is mostly `PyQt6` → `PySide6` imports plus `pyqtSignal` → `Signal`.

---

### P4: Bot-detection evasion and ad-skipping

**Evidence.** In `README_FEATURES.md` §4: "Stealth Playwright Integration… to bypass bot detection on major platforms" and "YouTube Master: Auto-skips ads."

**Impact.**
- This likely violates the terms of service of the targeted sites. It can get the user's accounts flagged or banned, because the browser profile with saved cookies is the user's.
- It contradicts the project's own "human-in-the-loop, never solves CAPTCHAs" position.
- It is a reputational and portfolio risk, since reviewers will notice.

**Solution.**
1. Remove or disable the stealth arguments by default, and use a normal, honest browser profile.
2. Drop automatic ad-skipping. Keep plain playback control (play, pause, next).
3. Document an "automation etiquette" policy: no evasion, respect `robots.txt` for scraping, and hand off to the user whenever a site challenges the bot.

---

### P5: Fragile speech recognition

**Evidence.** It relies on Google ASR, and "misheard commands are a known weak point." Without Vosk or ffmpeg/Whisper, "noisy audio is simply dropped." The wake word is detected through VAD polling, and an always-on wake word is still on the roadmap.

**Impact.** Voice is the headline interaction mode, so poor recognition makes the whole agent feel unreliable. It also sends every utterance to Google, which is another privacy issue (see P6).

**Solution.**
1. **Make local STT the default:** `faster-whisper` (small or base model on CPU, or a GPU if one is present). Keep Google as the fallback rather than the primary.
2. **Use a dedicated wake-word engine** (openWakeWord or Porcupine), so audio only goes to STT after the wake word.
3. **Confirm low-confidence transcripts** ("Did you say 'delete downloads'?"), especially before anything DangerGate flags.
4. **Give feedback instead of silent drops:** "Sorry, I didn't catch that."
5. Track the misrecognition rate in telemetry.

---

### P6: Privacy claims vs. actual data flow

**Evidence.**
- The README says "Not a cloud SaaS — data stays on your machine. External calls only to free LLM APIs (Groq, Gemini)." But the fallback chain also includes OpenAI, DeepSeek, Mistral and Anthropic (paid services), and screen captures go to Gemini.
- Voice audio goes to Google ASR.
- Hand gestures load code from `cdn.jsdelivr.net` and a model from `storage.googleapis.com`.
- Playwright's `browser_session/` keeps login cookies on disk unencrypted.

**Impact.** Users may share sensitive content (screens, emails, documents) believing it stays local. Anyone with file access can take over the stored cookies' sessions.

**Solution.**
1. **Rewrite the claim honestly:** "Memory and logs stay local. Prompts, screenshots and voice are sent to the cloud providers you configure."
2. Add a **"local-only mode"** (`FLEXIE_LOCAL_ONLY=1`): Ollama plus local STT, with no cloud fallback, and a refusal when no local model can answer.
3. **Warn before screen capture** goes to a cloud model the first time, and offer an "always allow" setting.
4. **Vendor the MediaPipe assets** into `interface/static/` so gestures work offline and no third-party CDN is needed.
5. Store `browser_session/` in a user-only ACL folder, and document how to clear it. Optionally use a separate automation profile with no personal logins.

---

### P7: Global Ctrl+F hijack

**Evidence.** The features doc says the HUD registers Ctrl+F as a *global* hotkey, so "other apps lose Ctrl+F (Find)."

**Impact.** It breaks Find in every browser, editor and Office app while Flexie runs. This will annoy almost every user.

**Solution.** Change the default to an uncommon combination, such as **Ctrl+Alt+F** (already the launcher's default) or Win+Shift+F. Make it configurable through `FLEXIE_HOTKEY` in the HUD too, and show the active hotkey in the tray tooltip.

---

### P8: Six fixed localhost ports

**Evidence.** It uses UDP 9886, 9887 and 9888, WebSocket 8765, HTTP 8766 and REST 8768. If 8768 is taken, the API is silently disabled (only logged).

**Impact.** Port clashes with other dev tools cause confusing partial failures, such as an extension that "doesn't work" with no visible reason.

**Solution.**
1. **Consolidate.** Serve HTTP, WebSocket and REST from a single FastAPI app on one port, and replace the UDP links with that WebSocket or a named pipe. That takes six ports down to one or two.
2. **Allow dynamic ports.** Bind to port 0 if the default is busy, and publish the chosen ports in a runtime file (the project already does this for the UDP token).
3. **Show port failures in the UI**, not only in the log ("REST API disabled: port 8768 in use").

---

### P9: Single action-worker thread

**Evidence.** `ARCHITECTURE.md` §2.2 shows an action worker that runs "one command at a time," with a 90-second watchdog.

**Impact.** One slow command (a long research task, a slow LLM call, a hanging website) blocks every later command, including "stop" or "cancel." The watchdog only detects the hang. It doesn't recover.

**Solution.**
1. Add a **priority lane**: "stop," "cancel," "exit," "sleep" and approvals bypass the queue.
2. Move long-running work (research, build jobs, downloads) to **background tasks** that report progress, as build jobs already appear to do.
3. Support **cancellation**: cooperative cancel tokens checked between steps and inside `RunBudget`.
4. Make the watchdog actually recover (cancel or restart the stuck task, then tell the user).

---

### P10: Very large "god" modules

**Evidence.** These sizes come from the file inventory.

| File | Lines |
|---|---:|
| `interface/ui.py` | 2,453 |
| `core/orchestrator.py` | 1,563 |
| `core/router.py` | 1,426 (contains 197 regex overrides) |
| `engines/browser.py` | 1,239 |
| `interface/voice.py` | 1,074 |
| `core/jobs/manager.py` | 1,013 |

**Impact.** These files are hard to test, review and change safely, and they contribute to the low coverage. The router's 197 hand-written regexes are brittle, and overlapping patterns can quietly steal each other's intents.

**Solution.**
1. **`ui.py`:** split it into `orb_widget.py`, `spotlight.py`, `tray.py`, `dialogs/approval.py`, `dialogs/api_keys.py` and `ipc.py`.
2. **`orchestrator.py`:** extract the loops (reminder, intelligence, autosave, maintenance) into a `services/` package, and extract route resolution into its own class.
3. **`router.py`:** move the NL overrides into a **data file** (YAML or JSON) with an ID, priority and example phrases for each rule. Generate tests from the examples, and add a lint that detects overlapping patterns.
4. Medium term: add a small **embedding-based or tiny-model intent classifier** as a second stage after regex. This is already hinted at in the roadmap as "dedicated small routing model."

---

### P11: Dead code, legacy shims, and a risky removal plan

**Evidence.**
- Four `adapters/*_adapter.py` "legacy shims" are imported by nothing, plus `agents/memory_agent.py`, `agents/verification_agent.py`, `agents/planner/planner.py` and `core/action_command.py`.
- The roadmap says to "Remove the unused LangGraph loop (`core/agent_loop.py`)," **but `core/brain.py` imports it**.

**Impact.** Dead code confuses contributors and inflates the codebase. Removing `agent_loop.py` as planned would **break `brain.py`**.

**Solution.**
1. First remove the import from `brain.py` (or confirm it is guarded and optional), then delete `agent_loop.py` and drop LangGraph from the requirements.
2. Delete the unused shims and agents in one PR after confirming P1-style runtime checks.
3. Run `vulture` or a similar dead-code tool in CI as a warning.

---

### P12: Inconsistent approval timers between layers

**Evidence.**
- README: the permission system's approval TTL is **120 s**, and the controller's is **60 s**.
- Features doc: "120 s pending, 60 s once granted."
- `ARCHITECTURE.md` §2.3: the controller's pending confirmation "expires after **60 s**."

So there are two layers with two different *pending* timers, and it is unclear which one governs what the user experiences.

**Impact.** This is a small safety risk, plus user confusion ("I said yes and it didn't run"). Duplicated state in two layers can drift further apart.

**Solution.** Make **one source of truth** for approval state (the `PermissionSystem`), have the controller read from it, define the TTLs in a single config, and add a test asserting the end-to-end behaviour: a "yes" at 61 s and at 119 s, and what happens in each case.

---

### P13: Vision depends on a single provider

**Evidence.** "Only Gemini can look at images." If Gemini returns a 503 or has no key, Flexie falls back to OCR.

**Solution.** Add the vision-capable models the project already has clients for (OpenAI GPT-4-class vision models and Anthropic Claude models both accept images), plus a **local option** (an Ollama vision model such as LLaVA or Qwen-VL) for local-only mode. Route images only to providers flagged `vision=True`, as the code already does.

---

### P14: Fragile web automation

**Evidence.** "If a website (e.g., Gmail) significantly changes its HTML layout, specific automation scripts may fail."

**Solution.**
1. Use **official APIs** where they exist. Email already uses IMAP, so drop any Gmail web-scraping path. YouTube has a Data API.
2. For the remaining sites, prefer **accessibility and role-based locators** (`get_by_role`, `get_by_label`) over CSS selectors.
3. Add a **self-check**: when an expected element is missing, report "Site layout changed, automation for X needs updating" instead of failing silently.

---

### P15: Unbounded storage growth

**Evidence.** The dev-jobs `workspace/` "can grow large; no automatic cleanup." `flexie_activity.log` can be verbose. There are many separate SQLite databases.

**Solution.** Add a retention policy (for example, delete failed or abandoned jobs after N days, cap the workspace at X GB, or keep the last N projects), a `flexie cleanup` command, and a disk-usage line in the self-model's "what are you doing" answer.

---

### P16: Windows-only

**Evidence.** It depends on `pycaw`, `comtypes`, `os.startfile`, `ctypes` hotkeys and `win32`.

**Assessment.** This is acceptable by design, but it limits who can use the project.

**Solution (if wanted).** Put OS-specific actions behind a `platform/` interface (`volume`, `brightness`, `open_app`, `hotkey`) with a `windows.py` implementation, then add `macos.py` and `linux.py` gradually. Keep cross-platform modules (brain, router, memory, jobs) free of Windows imports, which also makes CI on Linux runners meaningful.

---

### P17: Docs drift and contradictory claims

| Claim | Reality in the docs |
|---|---|
| "Zero-config" | Requires a `.env` with API keys, plus Playwright install |
| "30+ free plugins" | Plugins are opt-in; there is no `plugins/` folder by default, so nothing loads |
| "Data stays on your machine" | Prompts, screenshots and audio go to cloud providers (P6) |
| "Every query gets a Markdown result in the dashboard" | The dashboard only opens on request |
| "Remove unused agent_loop" | `brain.py` imports it (P11) |
| 72 test files (README) | 70 (CI diagram) |
| Flow diagrams in ARCHITECTURE | Hand-written; the doc itself warns they may be stale |
| Footer "Flexiee 2.0" | Typo |

**Solution.** Generate numbers (test counts, intent counts, module counts) from code in CI. Add a "claims checklist" to the release process. Rewrite the marketing lines to match reality, because honest claims read better to reviewers than inflated ones.

---

### P18: Heavy setup that degrades silently

**Evidence.** The optional pieces are ChromaDB, webrtcvad, Docker, Tesseract, Vosk, ffmpeg, Node/npm (MCP) and Playwright Chromium. Missing pieces degrade quietly. For example, the vector store returns `[]` without ChromaDB, and the REST API is disabled when its port is taken.

**Solution.**
1. **`python main.py --doctor`** (building on the unused `utils/preflight.py`), which prints a ✅/⚠️/❌ table of every optional component and what is lost without it.
2. Expose the same report through the self-model: "what can't you do right now?"
3. Provide an **installer or a single `setup.ps1`** that installs the common extras.

---

## 4. Prioritised action plan

### Phase A: Quick wins (1–3 days)
- [ ] Change the default hotkey from Ctrl+F to Ctrl+Alt+F (P7)
- [ ] Disable stealth or bot-evasion arguments and ad-skipping (P4)
- [ ] Rewrite the "zero-config," "30+ plugins" and "data stays local" claims (P6, P17)
- [ ] Unify the approval TTLs and add an end-to-end TTL test (P12)
- [ ] Surface port and dependency failures in the HUD (P8, P18)
- [ ] Fix the doc typos and counts; generate counts in CI (P17)

### Phase B: Correctness and trust (1–2 weeks)
- [ ] Verify at runtime whether `model_hub`, `traces/collector`, `agents/scoped` and `inference/registry` are used, then wire them in or delete them (P1)
- [ ] Remove the `agent_loop` import from `brain.py`, then delete the module and LangGraph (P11)
- [ ] Delete the unused legacy shims (P11)
- [ ] Add a nightly live-integration smoke suite (P2)
- [ ] Raise the coverage floor to 50%, and to 80% on safety modules (P2)
- [ ] Add `--doctor` using `utils/preflight.py` (P18)

### Phase C: Experience and resilience (2–4 weeks)
- [ ] Local STT (faster-whisper) plus a dedicated wake-word engine (P5)
- [ ] Priority lane and cancellation for the action worker (P9)
- [ ] Additional vision providers, including a local one (P13)
- [ ] A local-only mode, and vendored MediaPipe assets (P6)
- [ ] Workspace retention and cleanup (P15)

### Phase D: Structural (1–2 months)
- [ ] Port PyQt6 to PySide6 (P3)
- [ ] Split `ui.py`, `orchestrator.py` and `router.py`; move NL overrides to a data file with generated tests (P10)
- [ ] Consolidate ports into one FastAPI server (P8)
- [ ] Platform abstraction layer for future macOS and Linux support (P16)

---

## 5. Strengths worth keeping

- **A safety-first controller.** It does per-clause DangerGate checks, NFKC-normalised blocklists, one-shot grants, and refuses impure approvals ("ok but first delete…").
- **Honest failure handling.** LLM failure text is never cached, parsed or written into code (`core/llm_failure.py`).
- **A file path jail** that handles UNC paths, 8.3 names, junctions and NTFS streams.
- **Untrusted-content taint** for web, mail, MCP and clipboard input.
- **Lazy startup**: 14.5 s down to 1.9 s.
- **Grounded self-awareness.** Questions about Flexie itself are answered from live state, never by the LLM.
- **A build-job verifier** that rejects stubs and failure text, with git commits per phase and undo.
- **Docs generated from code** (`gen_architecture.py`). That generator is what made this review possible.

---

## 6. Open questions for the author

1. Is `core/model_hub.py` loaded by name anywhere? If not, was Phase 5 ever active?
2. Which pending-approval timer wins in practice, the controller's 60 s or the permission system's 120 s?
3. Which OS does CI run on? If it's Linux, which Windows-only paths are skipped?
4. Is the stealth Playwright configuration still active by default?
5. Is the goal open-source distribution (then fix P3 first) or a personal and portfolio project (then prioritise P1, P2 and P5)?
