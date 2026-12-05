# OpenJarvis agent internals: understanding, planning, tools, memory, interruption, safety

Project identity: OpenJarvis is the Apache-2.0, local-first personal-AI framework from Stanford (Intelligence Per Watt / Scaling Intelligence), repo github.com/open-jarvis/OpenJarvis, docs open-jarvis.github.io/OpenJarvis, paper arXiv 2605.17172 "OpenJarvis: Personal AI, On Personal Devices". It is NOT the older "Jarvis" voice-assistant projects. Source for identity: [GitHub README](https://github.com/open-jarvis/OpenJarvis), [arXiv](https://arxiv.org/pdf/2605.17172). Note: the arXiv PDF body could not be read (compressed); no claim below comes from the paper text. Code reads were via raw.githubusercontent.com `main` branch on 2026-12-05 and are summarized by a fetch tool (a small model), so treat line-level paraphrase as moderately reliable.

## 1. Intent understanding and tool selection (keyword vs LLM, arg validation, clarification)

### Takeaway
Tool selection is LLM-driven (OpenAI-style function calling in `OrchestratorAgent`, text ReAct in `NativeReActAgent`); no keyword/regex intent router was found. Argument validation is shallow (JSON-object check only), and there is no clarifying-question mechanism: missing args default to `{}` and the tool simply fails and the model sees the error.

### Cited Findings
- Eight built-in agents: scheduled `morning_digest`; on-demand `deep_research`, `orchestrator`, `native_react`, `native_openhands` (CodeAct), `simple`; continuous `monitor_operative`, `operative`. "Every skill is a tool"; agents discover them from a catalog and invoke on demand. — [README](https://github.com/open-jarvis/OpenJarvis)
- Agent class hierarchy: `BaseAgent` (ABC, `agents/_stubs.py`), `ToolUsingAgent` (`accepts_tools=True`), registered via `@AgentRegistry.register("name")`. `SimpleAgent` is single-turn no tools; `OrchestratorAgent` is a multi-turn tool-calling loop with function-calling and structured modes; `NativeReActAgent` is Thought-Action-Observation. — [Architecture overview](https://open-jarvis.github.io/OpenJarvis/architecture/overview)
- `OrchestratorAgent._run_function_calling` (default): `openai_tools = self._executor.get_openai_tools()`, passed as `tools=` to `self._generate`. If the model returns no `raw_tool_calls`, its content is the final answer. Otherwise each dict becomes a `ToolCall` and results go back as `Role.TOOL` messages keyed by `tool_call_id`. — [orchestrator.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/orchestrator.py)
- `_run_structured` mode: model emits `THOUGHT:` / `TOOL:` / `INPUT:` / `FINAL_ANSWER:` lines parsed by `_parse_structured_response`; observation fed back as user message `"Observation: ..."`. `_normalize_structured_tool_input` wraps free text into JSON if the tool has a single string parameter. — [orchestrator.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/orchestrator.py)
- Tools are described to the model via `ToolSpec` (`name`, `description`, `parameters` JSON-schema dict, `category`, `cost_estimate`, `latency_estimate`, `requires_confirmation`, `timeout_seconds` default 30, `required_capabilities`, `metadata`); `to_openai_function()` emits `{"type":"function","function":{...}}` using `get_tool_description_override(name) or spec.description` (a hook so learned/optimized descriptions can replace static text). — [tools/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/_stubs.py)
- Argument validation in `ToolExecutor`: unregistered tool -> failed `ToolResult`; `json.loads` failure -> "Invalid arguments JSON: ..."; non-dict -> rejected. No JSON-schema validation or required-field check was described. — [tools/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/_stubs.py)
- ReAct: `REACT_SYSTEM_PROMPT` requires `Thought:`+`Action:`+`Action Input:` or `Thought:`+`Final Answer:`. `_parse_response` supports a strict JSON path (rejects duplicate keys, NaN, action+final_answer together) and a regex text path. Empty `Action Input:` becomes `"{}"`; missing JSON `action_input` defaults to `{}`. Unparseable JSON ends the run with "Could not parse the model's ReAct response." (deliberately omits decoder text because it may contain sensitive args); plain text with no markers is returned as the final answer. — [native_react.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/native_react.py)
- `AgentContext` has only `conversation`, `tools`, `memory_results`, `metadata`; no pending-question, `ask_user` or clarification handling in `agents/_stubs.py`. `interactive`/`confirm_callback` gate tool execution only, not clarification. — [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)

### Inferences
- OpenJarvis relies on the LLM to notice and ask about missing parameters in plain text; the framework itself has no slot-filling, so a pending-question state would have to be built by the caller. Flexie's regex/keyword router plus explicit pending-question state is more structured than what was found here.

### Gaps
- Whether `deep_research` / `operative` agents have planner or ask-user steps was not read. Whether a router (`learning` / model-routing module) picks the agent or model per query is UNVERIFIED; the paper cites "llmrouter" work but its text was unreadable.

## 2. Agent loop (style, limits, loop detection, retries, replanning, timeouts)

### Takeaway
Loops are bounded ReAct/function-calling (default `max_turns` 10) with a `LoopGuard` (identical-call, ping-pong, per-tool budget, context compression). There is no explicit planner or replanning; recovery is by feeding failed `ToolResult`s back as observations. No retry/backoff in the agent layer; tool timeouts exist in `ToolExecutor`.

### Cited Findings
- `max_turns`: `for _turn in range(self._max_turns)`; `_default_max_turns = 10`; resolution order explicit arg -> config `agent.max_turns` -> class default -> 10. On exhaustion `_max_turns_result` emits `AGENT_TURN_END` with `max_turns_exceeded=True` and returns last non-empty content or "Maximum turns reached without a final answer." — [orchestrator.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/orchestrator.py), [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)
- `LoopGuard` (`agents/loop_guard.py`, Rust backend if available, Python fallback), `LoopGuardConfig`: `enabled=True`, `max_identical_calls=3`, `ping_pong_window=6`, `poll_tool_budget=5`, `max_context_messages=100`, `warn_before_block=True`. Identical calls detected by SHA-256 (16 hex) of `"tool:arguments"`; ping-pong detects A-B-A-B and A-B-C-A-B-C; poll budget is a plain per-tool call cap (not result-change aware). With warn-before-block, first trigger warns, repeat blocks. Publishes `LOOP_GUARD_TRIGGERED`. Blocked calls return a failed `ToolResult` "Loop guard: <reason>" to the model. — [loop_guard.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/loop_guard.py)
- `LoopGuard.compress_context` runs when message count > 100: (1) replace old tool results with "[Tool result truncated]", (2) sliding window, (3) drop middle, (4) keep system + last 4 messages. — [loop_guard.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/loop_guard.py)
- `_check_continuation`: if `finish_reason == "length"`, appends "Continue from where you left off." up to `max_continuations` (default 2). — [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)
- Parallel tool calls: when `parallel_tools` and >1 call, governance checks run sequentially first, approved calls run in a `ThreadPoolExecutor`, results re-emitted in original order. — [orchestrator.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/orchestrator.py)
- Tool timeout: `spec.timeout_seconds or default_timeout` through a process-wide bounded runner (8 workers, 8 pending slots); on expiry future cancelled, `TOOL_TIMEOUT` published; Python cannot kill a running thread. Rate limiting (`agent_id:tool_name`) is the first gate (`RATE_LIMITED`). — [tools/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/_stubs.py)
- Other agents: `RLMAgent` (recursive LM, persistent REPL), `NativeOpenHandsAgent` (CodeAct), `OpenHandsAgent` (wraps openhands-sdk), `ClaudeCodeAgent` (Claude Agent SDK via Node subprocess), `OperativeAgent`/`MonitorOperativeAgent` (persistent, scheduled). — [Architecture overview](https://open-jarvis.github.io/OpenJarvis/architecture/overview)
- `_generate` has no retry/timeout logic in the agent layer; only allowlisted engine options (`num_ctx`, `num_gpu`). — [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)

### Inferences
- "Not getting stuck" = hard turn cap + LoopGuard + error-as-observation, not planning. Cheap ideas transferable: hash-based repeated-call detection with warn-then-block, and old-tool-result truncation.

### Gaps
- Retry/backoff may exist in engine adapters (not read). Plan-execute behavior of `deep_research`, `operative` not read. Skill `steps` pipeline (`SkillExecutor`) is sequential but its failure semantics were not read.

## 3. Tool and skill system (definition, registration, discovery, permissions, MCP, third-party)

### Takeaway
Tools are `BaseTool` classes registered with `@ToolRegistry.register`; "skills" (agentskills.io SKILL.md format) are wrapped as `SkillTool`s and installable from Hermes/OpenClaw/GitHub; MCP servers are configured in `config.toml` and their tools offered to tool-using agents, gated by capabilities.

### Cited Findings
- `BaseTool` ABC + `ToolSpec` + `ToolExecutor` in `tools/_stubs.py`; built-ins include `CalculatorTool` (AST-safe eval), `ThinkTool`, `RetrievalTool`, `LLMTool`, `FileReadTool`; the per-agent tool list is set under `[agent]` in config. — [Architecture overview](https://open-jarvis.github.io/OpenJarvis/architecture/overview)
- Skills: `SkillManifest` (`skills/types.py`; fields incl. `steps`, `required_capabilities`, `signature`, `depends`, `user_invocable`, `disable_model_invocation`), `SkillParser` (strict + tolerant passes, `FIELD_MAPPING`), `SkillManager.discover(paths)` in precedence order with dependency-cycle check (Kahn) and max depth 5, `SkillImporter` with `HermesResolver`, `OpenClawResolver`, `GitHubResolver` (translates external tool names e.g. Bash -> `shell_exec`; scripts copied only with `--with-scripts`; `.source` provenance file with commit SHA). `SkillTool` wraps each skill; an `<available_skills>` XML catalog goes into the system prompt. A parent skill must declare the union of child capabilities. — [Skills architecture](https://open-jarvis.github.io/OpenJarvis/architecture/skills/)
- MCP: `mcp/` package with `client`, `loader`, `protocol`, `server`, `transport` modules. Config `[tools.mcp]`: `enabled`, `servers` (inline JSON or file path confined to the config dir), per-server `name`, `url`, `token`, `command`, `args`, `include_tools`, `exclude_tools`. Streamable HTTP (httpx, `Mcp-Session-Id`, 10s connect/60s request timeout) or stdio subprocess. MCP tools offered only to tool-using agents (`native_react`, `orchestrator`), filtered by the agent's tool list; failed servers are skipped. Remote MCP tools require the `tool:invoke` capability. — [MCP guide](https://open-jarvis.github.io/OpenJarvis/user-guide/mcp-external-servers/), [Security guide](https://open-jarvis.github.io/OpenJarvis/user-guide/security/)
- Capability RBAC: profiles `shared`/`server` use `default_deny=true`; baseline grants `file:read`, `network:fetch`, `memory:read`, `memory:write`; code exec, file write, channel send, scheduling, admin need explicit grants; policy JSON keyed by agent ID with `_default`. The personal/default profile keeps checks opt-in, and (System Access page) `CapabilityPolicy` defaults to allow-all. `ToolExecutor` merges `required_capabilities` with `canonical_tool_capabilities(tool)` as a floor; denial publishes `CAPABILITY_DENIED`. — [Security guide](https://open-jarvis.github.io/OpenJarvis/user-guide/security/), [System access](https://open-jarvis.github.io/OpenJarvis/user-guide/system-access/), [tools/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/_stubs.py)

### Inferences
- The capability + confirmation + taint gates all sit in a single choke point (`ToolExecutor`), which is a clean design to mirror.

### Gaps
- `skills/security.py` "trust tiers" and skill `signature` verification: names only, behavior UNVERIFIED. Tool name namespacing for MCP not documented.

## 4. Memory (short-term, long-term, retrieval, profile, privacy)

### Takeaway
Three layers: SQLite-backed session history with consolidation/decay; a document store (SQLite/FTS5 default, FAISS/ColBERT/BM25/hybrid) with prompt context injection; and an async fact-extraction `MemoryService` plus a free-text `USER.md` profile. All local by default.

### Cited Findings
- Document memory: `MemoryBackend` ABC in `openjarvis.tools.storage._stubs`; `sqlite` (FTS5/BM25, default, `~/.openjarvis/memory.db`), `faiss_backend`, `colbert_backend`, `bm25`, `hybrid` (RRF, top_k*3 each). Ingest/chunk/embed (`all-MiniLM-L6-v2`, 384-d). `inject_context()` retrieves, filters by min score, caps token budget, adds a system message with source tags, controlled by `agent.context_from_memory`; config `[tools.storage]` (`context_top_k`, `context_min_score`, `context_max_tokens`, `chunk_size`, `chunk_overlap`). — [Memory architecture](https://open-jarvis.github.io/OpenJarvis/architecture/memory/)
- Agent facts: `memory/service.py` `MemoryService` queues exchanges (`submit()`, `CHAT_EXCHANGE_COMPLETED` events), worker thread runs `FactExtractor.extract()` (LLM), stores via `FactStore.add_many_with_trust()` at `TRUST_AUTO`; scanner-flagged facts go in at `TRUST_UNTRUSTED` (quarantined, filtered from model-facing paths per docstring); high/critical injection findings skip the whole exchange; scanner failure fails open; queue full -> exchange dropped. — [memory/service.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/memory/service.py)
- Sessions: `sessions/session.py` `SessionStore` (SQLite `sessions.db`, tables `sessions`, `session_messages`), `SessionIdentity` links user across channels, `get_or_create()` resumes the latest active session or starts a new one after `max_age_hours`; consolidation at `consolidation_threshold=100` messages summarizes only first 10 old messages (each cut to 100 chars), so older content is lost; `decay()` deletes expired sessions. — [session.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/sessions/session.py)
- User profile: `tools/user_profile_manage.py` reads/edits plain-text `USER.md` (`add`, `update`, `remove`, `read`); unencrypted, substring matching; reported edge-case bugs with empty `entry` (remove deletes all lines). — [user_profile_manage.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/user_profile_manage.py)
- `AgentContext.memory_results` exists but `_build_messages` never reads it (injection happens elsewhere). — [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)
- Privacy: data is local files; no encryption or access control described. File policy `filter_sensitive_paths()` keeps sensitive files out of memory ingestion. — [Memory architecture](https://open-jarvis.github.io/OpenJarvis/architecture/memory/), [Security architecture](https://open-jarvis.github.io/OpenJarvis/architecture/security/)

### Inferences
- Memory-poisoning defence (trust levels + scan before extraction) is a notable pattern; the lossy session summarizer is a weakness.

### Gaps
- Fact recall path (where `FactStore` facts are injected into prompts) not read. `memory/extractor.py` prompt not read.

## 5. Interruption and cancellation

### Takeaway
No cancellation mechanism was found in the agent loops, base classes, or docs: only max_turns, tool timeouts, and LoopGuard. No voice barge-in evidence found.

### Cited Findings
- `OrchestratorAgent`, `NativeReActAgent` and `BaseAgent`/`ToolUsingAgent` contain no cancellation token, stop flag or KeyboardInterrupt handling; exits are final answer, parse error, or max turns. — [orchestrator.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/orchestrator.py), [native_react.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/native_react.py), [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)
- System Access docs document no stop/cancel mechanism; `shell_exec` timeout default 30s, cap 300s; `agent_kill` requires confirmation (manages agents). — [System access](https://open-jarvis.github.io/OpenJarvis/user-guide/system-access/)
- Tool timeouts cancel the future but cannot stop a running Python thread. — [tools/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/_stubs.py)
- `GuardrailsEngine.stream()` scans output only after the stream ends, so BLOCK cannot retract delivered tokens. — [Security architecture](https://open-jarvis.github.io/OpenJarvis/architecture/security/)

### Inferences
- Interrupt handling is a gap in OpenJarvis; Flexie can legitimately differentiate here.

### Gaps
- Server-side (`jarvis serve`) SSE disconnect handling, scheduler pause/cancel tools, frontend `useSpeech.ts` voice behavior, and any barge-in: not read, UNVERIFIED. A web search for cancel behavior returned nothing about OpenJarvis.

## 6. Safety and permissions

### Takeaway
Layered but mostly opt-in: capability RBAC, taint-based sink policy, outbound boundary guard, prompt-injection fencing of tool output, rate limits, secret/PII scanning, optional Docker sandbox, and confirmation for only three tools. Defaults on personal installs are permissive.

### Cited Findings
- `ToolExecutor` gate order: arg parse -> rate limit -> boundary guard (`check_outbound` redact/block for non-local tools) -> capabilities -> taint -> confirmation -> `TOOL_CALL_START` -> timeout execution -> injection scan of non-local output (high/critical wrapped in "UNTRUSTED EXTERNAL CONTENT" fence, `SECURITY_ALERT`) -> `TOOL_CALL_END` (result truncated to 10,240 chars). — [tools/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/_stubs.py)
- Taint (`security/taint.py`): labels `PII`, `SECRET`, `USER_PRIVATE`, `EXTERNAL`; `SINK_POLICY` forbids PII/SECRET at `web_search`, `http_request`; SECRET at `channel_send`, `code_interpreter`, `file_write`; `auto_detect_taint` regexes on tool output feed a session-wide taint set. — [taint.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/security/taint.py)
- Confirmation: only `shell_exec`, `git_commit`, `agent_kill` have `requires_confirmation`. `jarvis chat` prompts every call; `jarvis ask`/`agent ask`, HTTP server and desktop app auto-approve; embedded `SystemBuilder` without callback fails closed. `security.enforce_tool_confirmation` is accepted but not enforced. Capability grants do not bypass confirmation. — [System access](https://open-jarvis.github.io/OpenJarvis/user-guide/system-access/), [Security guide](https://open-jarvis.github.io/OpenJarvis/user-guide/security/)
- Governance hook `before_tool_call`: exceptions deny; only literal `True` allows; denial returned to the model as failed `ToolResult` telling it to try another approach. Governance denial checked before loop guard. — [orchestrator.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/orchestrator.py)
- Scanners: `SecretScanner` (API keys, PEM, DB URLs), `PIIScanner` (SSN, cards, email, phone, IPv4); `GuardrailsEngine` modes warn (default) / redact / block (`SecurityBlockError`); `AuditLogger` to `~/.openjarvis/audit.db`; `is_sensitive_file()` blocks `.env`, `*.pem`, `*.key`, `id_rsa`, `.netrc` in `FileReadTool`. — [Security guide](https://open-jarvis.github.io/OpenJarvis/user-guide/security/)
- Sandbox: `shell_exec` has no allowlist/sandbox by default (runs as user); `code_interpreter` uses a coarse pattern blocklist in a subprocess; `[sandbox] enabled=true, runtime="docker"` runs tools in containers (off by default); `docker_shell_exec`, `code_interpreter_docker` recommended for untrusted work; `allowed_dirs` limits don't apply to `shell_exec`/`apply_patch`/`code_interpreter`; `SandboxedAgent`, `ContainerRunner`, `MountAllowlist`. — [System access](https://open-jarvis.github.io/OpenJarvis/user-guide/system-access/), [Architecture overview](https://open-jarvis.github.io/OpenJarvis/architecture/overview)
- Secrets: MCP tokens sent as Bearer headers; docs advise `chmod 600` on config. Module names `credential_stripper`, `subprocess_sandbox`, `signing`, `boundary` appear in API nav but not described. — [MCP guide](https://open-jarvis.github.io/OpenJarvis/user-guide/mcp-external-servers/), [Security architecture](https://open-jarvis.github.io/OpenJarvis/architecture/security/)

### Inferences
- Strengths to borrow: capability floor that specs cannot weaken, session taint to stop exfiltration, quarantine trust levels in memory. Weaknesses: unconfirmed destructive actions via server/desktop, shell with no sandbox by default.

### Gaps
- Injection scanner patterns, credential stripper, signing verification, `subprocess_sandbox`: UNVERIFIED (not read).

## 7. Conversation management (pending questions, follow-ups, references)

### Takeaway
Follow-ups work only through replaying session history to the LLM; no explicit pending-question state or reference resolver ("that mail") was found.

### Cited Findings
- `_build_messages` order: one merged system message, prior non-system context messages, current user input; no reference-resolution logic. — [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)
- `SessionStore.get_or_create()` resumes the latest active session (including cross-channel identity); expired sessions start fresh without carrying context. — [session.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/sessions/session.py)
- `_apply_persona` appends persona and current-time sections to the system prompt. — [agents/_stubs.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/agents/_stubs.py)

### Inferences
- "That mail" resolution relies on the LLM seeing earlier tool results in the history (subject to LoopGuard truncation of old tool results and session consolidation), which can lose the referent.

### Gaps
- Channel/gateway layers and the server chat endpoint were not read; they may add state. UNVERIFIED.
