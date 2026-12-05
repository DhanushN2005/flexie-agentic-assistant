# Claude-style tool-using agents vs Alexa (classic NLU) vs Alexa+: what a desktop voice assistant can learn

Research date: 2026-12-05. Sources fetched directly from Anthropic docs (platform.claude.com, code.claude.com), the MCP spec, Amazon developer docs and Amazon's own announcement pages. Claims that rest on press or aggregators are flagged. Anything Amazon has not published is listed under Gaps as UNDISCLOSED rather than guessed.

## 1. Claude tool use loop, tool description/selection, clarifying questions, parallel calls

### Takeaway
Claude's loop is a plain request/response cycle that the application owns: the model emits `tool_use` blocks, the app executes them and returns `tool_result` blocks, repeating until the model stops calling tools. Tool choice is made by the model from natural-language descriptions (no keyword/intent table), steerable by `tool_choice` and the system prompt.

### Cited Findings
- Claude "determines when to call a tool based on the user's request and the tool's description", returning a structured call that the app runs (client tools) or Anthropic runs (server tools) — [Tool use overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)
- Loop mechanics: response has `stop_reason: "tool_use"` with one or more `tool_use` blocks; app runs them, appends the assistant content unchanged, adds a user message with one `tool_result` per `tool_use` (even if the tool failed), and repeats while `stop_reason` is `tool_use` — [Handle tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)
- With default `tool_choice: auto`, Claude decides each turn whether to call a tool or answer directly: it calls when the request maps to a tool's described capability and the answer is not already in context; it answers directly for stable knowledge, creative tasks, conversational turns. This is steerable via system prompt — [Tool use overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)
- `tool_choice` options: `auto`, `any` (must use some tool), `tool` (force a named tool), `none`. Forced use is not supported on some current models (e.g. Opus 5.5, Sonnet 5.5, Fable 5.x return 400 for `any`/`tool`); docs recommend `auto` plus `strict: true` instead — [Define tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools)
- Tool definition = `name`, `description`, `input_schema` (JSON Schema), optional `input_examples`. Docs say detailed descriptions are "by far the most important factor in tool performance": what it does, when to use and not use it, what each parameter means, caveats; aim for 3-4+ sentences — [Define tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools)
- Further guidance: consolidate related operations into fewer tools with an `action` parameter; namespace names (`github_list_prs`); return only high-signal data with stable identifiers — [Define tools](https://platform.claude.com/docs/en/agents-and-tools/tool-use/define-tools)
- Anthropic's older design essay: write tool descriptions "like a docstring for a junior developer", include edge cases and clear boundaries between similar tools, poka-yoke arguments (e.g. require absolute file paths) — [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)
- `strict: true` guarantees tool calls match the schema exactly, eliminating missing/invalid parameters — [Tool use overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview); [Handle tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)
- Clarifying questions: when required parameters are missing, "Claude Opus is much more likely to recognize that a parameter is missing and ask for it"; Sonnet "might ask" but "might also infer a reasonable value" (example: guessing a location for "What's the weather?"). The docs say this behavior "is not guaranteed". There is no dedicated clarify API; asking is just a normal text turn with no `tool_use` — [Tool use overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)
- Parallel tool calls: Claude 4 and later "make parallel tool calls by default when a request benefits from multiple tools"; several `tool_use` blocks can appear in one assistant turn. The API does not prescribe execution order; docs suggest running independent read-only calls in parallel and side-effecting or order-dependent calls sequentially — [Parallel tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use)
- Disable with `tool_choice: {"type":"auto","disable_parallel_tool_use": true}` (at most one tool per response) — [Parallel tool use](https://platform.claude.com/docs/en/agents-and-tools/tool-use/parallel-tool-use)
- Tool results from the outside world (web pages, inbound email) must be treated as untrusted (indirect prompt injection); keep them inside `tool_result` blocks — [Handle tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)
- Many tools: a server-side "tool search" tool lets Claude discover and load tools on demand ("thousands of tools") — [Tool use overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)

### Inferences
- A keyword-free assistant can be built by giving every capability a rich description and letting the LLM choose; the quality lever is description text plus examples, not a trained intent classifier.
- Because clarification is model-discretionary and model-dependent, a deployed assistant that needs reliable asking should enforce required parameters in its own code (strict schemas plus an app-level "missing slot" check), not trust the model.

### Gaps
- How Claude internally ranks tools is not published (only the observable behavior above).

## 2. Claude: long-running tasks, interruption/cancellation, step budgets, error recovery

### Takeaway
Anthropic's guidance is that the app loop must carry its own iteration cap, treat hitting it as an incomplete run, return errors to the model with `is_error`, and stop batches at first failure. Long-running work is handled by background subagents and file-based memory rather than one long call.

### Cited Findings
- Agent loop = "LLMs using tools based on environmental feedback in a loop"; typical stopping conditions include "a maximum number of iterations"; agents can "pause for human feedback at checkpoints or when encountering blockers" — [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)
- Computer-use docs: loop runs until Claude returns no tool calls or the iteration limit is reached; example uses `max_iterations=10`; "treat reaching it as an incomplete run to report, not a success" — [Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
- SDK tool runners expose `max_iterations` (e.g. 10 in the memory-tool examples) — [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Errors: return `tool_result` with `is_error: true`; "Claude might then call the tool again ... so limit how many retries your loop allows." Write instructive errors ("Rate limit exceeded. Retry after 60 seconds") so Claude can adapt — [Handle tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)
- Batched computer-use actions: run in order, "stop at the first failure", and answer every remaining block with an `is_error` result "Not executed: an earlier computer action in this turn failed." — [Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
- MCP draws the same line: protocol errors vs tool execution errors (`isError: true`) that "language models can use to self-correct and retry"; clients SHOULD implement timeouts for tool calls — [MCP spec: Tools](https://modelcontextprotocol.io/specification/latest/server/tools)
- Claude Code subagents: foreground ones block the main conversation; background ones run concurrently, their permission prompts surface in the main session, and "press Esc to deny that one call"; results come back as a completion notification in a later turn — [Subagents](https://code.claude.com/docs/en/sub-agents)
- Limits in Claude Code: subagent nesting default 3 layers, up to 20 concurrent subagents (configurable by env vars) — [Subagents](https://code.claude.com/docs/en/sub-agents)
- Memory tool injects a protocol: "ASSUME INTERRUPTION: Your context window might be reset at any moment, so you risk losing any progress that is not recorded in your memory directory" — [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Multi-session pattern: initializer session creates progress log + feature checklist; later sessions read it first; mark a feature complete only after end-to-end verification — [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)

### Inferences
- Loop detection beyond a raw iteration cap is not described in the Anthropic docs I read; "step budget + retry limit + stop-at-first-failure" is the documented set. A voice assistant should add its own repeated-call detection (same tool and args N times) on top.
- Cancellation in the API is the app's job: the model cannot be interrupted mid-call, but the app can stop the loop between turns, and can skip remaining tool blocks with an error result.

### Gaps
- No primary documentation found describing mid-generation cancellation semantics in the Messages API beyond closing a stream (not fetched; UNVERIFIED).
- Claude Code's Esc-to-interrupt for the main agent: only the subagent-prompt Esc was confirmed in text I read; general interrupt behavior not directly verified.
- `pause_turn` / long-running server tool handling is referenced in the docs ("Stop reasons and fallback") but I did not read that page.

## 3. Claude Code and computer use: permissions and confirmations

### Takeaway
Claude Code enforces permissions in the harness, not in the model: deny-then-ask-then-allow rules, modes that trade prompts for autonomy, and hooks. Computer-use docs tell integrators to require a human for consequential or consent-bearing actions, checked before each tool block in a batch.

### Cited Findings
- Default (manual) mode: reads inside the working directory need no approval; Bash commands, file edits, WebFetch and WebSearch ask first, with "Yes, and don't ask again" scoped per repository/command or to session end — [Configure permissions](https://code.claude.com/docs/en/permissions)
- "Rules are evaluated in order: deny, then ask, then allow. The first match ... determines the outcome" — [Configure permissions](https://code.claude.com/docs/en/permissions)
- "Permission rules are enforced by Claude Code, not by the model. Instructions in your prompt or CLAUDE.md shape what Claude tries to do, but they don't change these rules." — [Configure permissions](https://code.claude.com/docs/en/permissions)
- Modes: `acceptEdits`, `plan` (read-only exploration), `bypassPermissions` (skips prompts, for isolated containers/VMs only), plus an `auto` mode where a classifier reviews actions instead of the user; admins can disable bypass/auto in managed settings — [Configure permissions](https://code.claude.com/docs/en/permissions)
- PreToolUse hooks cannot override deny/ask rules: a matching ask rule still prompts even if the hook returns allow — [Configure permissions](https://code.claude.com/docs/en/permissions)
- Bash deny/ask rules match command text and are explicitly "not a security boundary around the program" (different invocation forms can evade) — [Configure permissions](https://code.claude.com/docs/en/permissions)
- Computer use baseline precautions: run in a dedicated VM/container with minimal privileges, avoid sensitive data, allowlist domains, and "ask a human to confirm decisions with meaningful real-world consequences, and any task requiring affirmative consent, such as accepting cookies, completing financial transactions, or agreeing to terms of service" — [Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
- Because a batch can finish a multi-step action in one turn, confirmation must be "before each `tool_use` block runs, not only once per response" — [Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
- Prompt injection: Claude may follow instructions found in web pages/images; Anthropic trained against it and added classifiers that scan tool output (e.g. screenshots) and steer the model to verify the instruction came from the user — [Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)
- MCP spec: "there SHOULD always be a human in the loop with the ability to deny tool invocations"; clients SHOULD show tool inputs before calling, prompt for confirmation on sensitive operations, log usage; tool annotations must be treated as untrusted unless from trusted servers — [MCP spec: Tools](https://modelcontextprotocol.io/specification/latest/server/tools)

### Inferences
- The strongest transferable pattern: put the confirmation gate in deterministic code keyed on tool metadata (read-only vs side-effecting, irreversible), not in the prompt.

### Gaps
- Exact auto-mode classifier criteria live on a separate page I did not read.

## 4. MCP, memory, subagents (Claude)

### Takeaway
MCP standardizes tool/resource/prompt exposure with discovery (`tools/list`), invocation (`tools/call`) and error semantics. Claude has three memory layers (CLAUDE.md, auto memory, API memory tool) and subagents that isolate context.

### Cited Findings
- MCP is "an open-source standard for connecting AI applications to external systems" (data sources, tools, workflows) — [MCP intro](https://modelcontextprotocol.io/docs/getting-started/intro)
- MCP tools are "model-controlled": the model discovers and invokes them from context; each tool has `name`, `description`, `inputSchema`, optional `outputSchema` and `annotations`; servers can send `list_changed` notifications; servers may return `input_required` results to ask for more input (elicitation) mid-call — [MCP spec: Tools](https://modelcontextprotocol.io/specification/latest/server/tools)
- Claude Code CLAUDE.md files are user-written persistent instructions loaded every session; auto memory is notes Claude writes itself (loaded from `MEMORY.md`, first 200 lines or 25KB) — [Memory](https://code.claude.com/docs/en/memory)
- API memory tool: client-side file directory `/memories`; Claude views/creates/edits/deletes files via normal tool calls; app controls storage; "just-in-time context retrieval" rather than loading everything; path-traversal validation is the app's responsibility; can be paired with context editing and compaction — [Memory tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/memory-tool)
- Subagents: markdown files with YAML frontmatter; own context window, tool allowlist/denylist, and permission rules; they do not see the parent conversation; only a summary returns; Claude delegates by matching the request to each subagent's `description` — [Subagents](https://code.claude.com/docs/en/sub-agents)
- Orchestrator-workers pattern: "A central LLM dynamically breaks down tasks, delegates them to worker LLMs, and synthesizes their results" — [Building effective agents](https://www.anthropic.com/engineering/building-effective-agents)

### Inferences
- Subagent delegation is the same mechanism as tool selection (descriptions matched against the request), which is a useful uniform design for a voice assistant: skills/handlers register a description, router asks an LLM.

### Gaps
- None material for this question beyond not reading the MCP architecture/security pages in full.

## 5. Alexa classic NLU: intents, slots, dialog management, confirmation

### Takeaway
Classic Alexa Skills Kit is a declarative intent+slot model: developers enumerate intents, sample utterances and typed slots; Alexa's NLU resolves an utterance to one intent plus slot values, and a dialog model can automatically elicit missing required slots and confirm before fulfillment.

### Cited Findings
- An intent is an action fulfilling a spoken request, with optional typed slots; each intent has sample utterances with slots in curly braces ("i want to visit {toCity}"); skills limited to 250 intents; built-in types like `AMAZON.DATE`, `AMAZON.City`; custom slot types for other lists — [Create the interaction model](https://developer.amazon.com/en-US/docs/alexa/custom-skills/create-the-interaction-model-for-your-skill.html)
- The internal matching algorithm is not explained on that page (it describes only the outcome) — same source
- Dialog model defines required slots, prompts for elicitation/confirmation, which slots or whole intent need confirmation, and validation rules — [Dialog interface reference](https://developer.amazon.com/en-US/docs/alexa/custom-skills/dialog-interface-reference.html)
- Question types: slot elicitation, slot confirmation (yes/no per slot), intent confirmation (yes/no on all gathered info before fulfillment), slot validation — same source
- `dialogState` values: `STARTED`, `IN_PROGRESS`, `COMPLETED`. `Dialog.Delegate` hands the next turn to Alexa's dialog model; `Dialog.ElicitSlot` asks for a named slot with your own prompt; `Dialog.ConfirmIntent` asks for confirmation, setting `confirmationStatus` to `CONFIRMED` or `DENIED` — check `CONFIRMED` before acting because a "no" still ends the dialog `COMPLETED` — same source
- Built-ins: `AMAZON.YesIntent`/`NoIntent` (answers to yes/no confirmation), `AMAZON.CancelIntent` ("cancel", "never mind", "forget it"; cancel a task or exit), `AMAZON.StopIntent` (exit; response must set `shouldEndSession` true/null), `AMAZON.FallbackIntent` (catches utterances matching no intent using an "out-of-domain" model built from the interaction model) — [Standard built-in intents](https://developer.amazon.com/en-US/docs/alexa/custom-skills/standard-built-in-intents.html)
- Interruption control in skills: per-response `playBehavior` (`REPLACE_ALL` cuts off current speech, `ENQUEUE` queues); Alexa Auto docs require barge-in (user can interrupt while Alexa speaks, then Alexa listens) — search results summarizing [ASK docs and Alexa Auto docs](https://developer.amazon.com/en-US/docs/alexa/alexa-auto/invoking-alexa.html); UNVERIFIED beyond the search summary (pages not opened)

### Inferences
- The required-slot / confirm-intent flow is exactly a state machine for "pending questions": STARTED -> IN_PROGRESS (awaiting slot X) -> awaiting confirm -> COMPLETED; the key bug-avoidance lesson is that "COMPLETED + DENIED" must not execute.
- Classic Alexa trades flexibility for predictability: nothing is understood that was not enumerated, which is the keyword-matching limitation an LLM router removes.

### Gaps
- Skill invocation routing (how Alexa picks which skill gets an utterance when the name is not said) is not covered in the pages I read.

## 6. Alexa+ architecture as publicly described

### Takeaway
Amazon publicly describes Alexa+ at a high level only: LLMs on Amazon Bedrock, a model-routing layer, "experts" that bundle systems/APIs/instructions, and SDKs for partners. How it selects experts/APIs, plans multi-step tasks, or handles barge-in is UNDISCLOSED in the sources I could find.

### Cited Findings
- Foundation is "powerful large language models (LLMs) available on Amazon Bedrock"; Amazon built "experts", "groups of systems, capabilities, APIs, and instructions that accomplish specific types of tasks"; cited breakthrough was "getting LLMs to orchestrate APIs reliably"; Alexa+ "is able to orchestrate across tens of thousands of services and devices" — [Amazon: tech upgrades powering Alexa+](https://www.aboutamazon.com/news/devices/new-alexa-tech-generative-artificial-intelligence)
- Amazon says a routing system matches each request to a model from Bedrock including Amazon Nova and Anthropic Claude to balance accuracy and speed — [Amazon: tech upgrades powering Alexa+](https://www.aboutamazon.com/news/devices/new-alexa-tech-generative-artificial-intelligence) (wording confirmed via search result summary; the direct page fetch did not echo that line, so treat the exact phrasing as moderately verified); corroborated by [TechCrunch](https://techcrunch.com/2025/02/26/amazon-says-that-alexa-is-model-agnostic)
- Multi-step tasks: example of finding an oven-repair provider, authenticating, arranging the repair and coming "back to tell you it's done" with "no need to supervise or intervene"; chained example (OpenTable reservation, Uber, text the plans) appears in Amazon's materials per search summary — [Amazon](https://www.aboutamazon.com/news/devices/new-alexa-generative-artificial-intelligence)
- Developer SDKs announced Feb 2025: Alexa AI Action SDK (real-time API calls with LLM reasoning), Alexa AI Web Action SDK (agentic navigation of partner websites via low-code defined steps), Alexa AI Multi-Agent SDK in preview (specialized agents alongside Alexa; "Alexa+ will interact with these agents on behalf of customers") — [Alexa developer blog](https://developer.amazon.com/en-US/blogs/alexa/alexa-skills-kit/2025/02/new-alexa-announce-blog)
- That blog does not describe API description format or selection logic; detail is behind early-access application — same source
- Alexa+ developer docs now include an MCP-based "add-ons" surface: each customer turn gets a response from Alexa and "your add-on participates one turn at a time"; "You influence Alexa's response through the data you return, not by scripting it directly"; "After interruptions, whether initiated by the customer or the system, Alexa resumes the conversation where appropriate"; "Treat each tool response as self-contained" — [Alexa+ add-ons: MCP conversation surface](https://developer.amazon.com/en-US/docs/alexaplus/add-ons/mcp-addon-conversation-surface.html)
- Context: Alexa+ "remembers the context, and can continue the conversation across any of your endpoints" — [Amazon](https://www.aboutamazon.com/news/devices/new-alexa-generative-artificial-intelligence)
- Calendar/email: send a photo of a schedule and have Alexa "add the details to your calendar"; "Add all early dismissals to my calendar"; forward school emails to Alexa for summary or action — [Amazon](https://www.aboutamazon.com/news/devices/new-alexa-generative-artificial-intelligence). Secondary press report (search summary, not a primary page): after a tennis-match email Alexa+ can add the event, and if an email holds several events it emails back asking which to add — UNVERIFIED (press)
- Privacy claims: Alexa Privacy dashboard, AWS infrastructure — [Amazon](https://www.aboutamazon.com/news/devices/new-alexa-generative-artificial-intelligence)
- Alexa+ adopted MCP for partner add-ons: this is evidenced only by the developer docs path `/alexaplus/add-ons/mcp-addon-conversation-surface`; the other pages in that section were not read.

### Inferences
- Alexa+ and Claude-style agents appear to converge on the same shape: LLM chooses among described capabilities (APIs/experts/MCP tools) rather than matching a fixed intent grammar, and partners return data that the assistant verbalizes. This is an inference from public statements, not a published design.
- The conversation-surface doc implies tool results are treated as data fed to the assistant's own response generator, which parallels `tool_result` in Claude's loop.

### Gaps (UNDISCLOSED or unverified)
- UNDISCLOSED: how Alexa+ chooses an expert or API for a request (no published algorithm; the "experts" term is defined only in one sentence).
- UNDISCLOSED: planning/step-budget/loop-detection and error-recovery logic for multi-step Alexa+ tasks.
- UNDISCLOSED: barge-in/interruption implementation for Alexa+ specifically; only the generic add-on statement that Alexa "resumes the conversation where appropriate" and legacy Alexa Auto/ASK docs on barge-in were found.
- UNDISCLOSED: confirmation policy for purchases or sends in Alexa+ (examples show autonomous completion; no primary doc on confirmation gates found).
- UNDISCLOSED: whether intent/slot NLU still sits anywhere in Alexa+ for smart home. One aggregator article (July 2026) claims an on-device LLM replaced intent-slot routing for smart home; I could not confirm it in Amazon material — [getaibook.com](https://getaibook.com/news/alexa-plus-shifts-smart-home-routing-to-local-llms-for-10mo/); treat as UNVERIFIED.
- No Amazon Science paper on Alexa+ orchestration was found in my searches.

## 7. Common design patterns and what to copy

### Takeaway
Both ecosystems converge on: LLM or NLU resolves intent to a described capability; a deterministic layer owns pending-question state, confirmation of risky actions, and loop limits; errors go back to the planner as data.

### Cited Findings
- Understanding without keywords: Claude selects tools from descriptions (Section 1); Alexa classic needs enumerated utterances and falls back to `AMAZON.FallbackIntent` for out-of-domain input (Section 5); Alexa+ is publicly described as LLM-based with API orchestration (Section 6).
- State machine for pending questions: Alexa's `dialogState` plus `ElicitSlot`/`ConfirmIntent` is a documented explicit machine ([Dialog interface reference](https://developer.amazon.com/en-US/docs/alexa/custom-skills/dialog-interface-reference.html)); Claude has none built in and the model's choice to ask is discretionary ([Tool use overview](https://platform.claude.com/docs/en/agents-and-tools/tool-use/overview)). MCP adds an `input_required` result for server-driven follow-up questions ([MCP Tools](https://modelcontextprotocol.io/specification/latest/server/tools)).
- Step budgets: explicit `max_iterations` and "treat as incomplete" ([Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)); retry limits on `is_error` ([Handle tool calls](https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls)); subagent depth and concurrency caps ([Subagents](https://code.claude.com/docs/en/sub-agents)).
- Loop detection: no primary source found for a documented repeated-call detector in either ecosystem.
- Confirming irreversible actions: harness-enforced ask rules in Claude Code ([Configure permissions](https://code.claude.com/docs/en/permissions)); per-block human confirmation for computer use ([Computer use tool](https://platform.claude.com/docs/en/agents-and-tools/tool-use/computer-use-tool)); MCP human-in-the-loop SHOULD; Alexa `ConfirmIntent` with check for `CONFIRMED`.
- Error recovery: return instructive errors to the model; stop batch at first failure; Alexa uses `FallbackIntent` and re-prompts.

### Inferences (design suggestions for a desktop voice assistant)
1. Keep an LLM router with rich per-capability descriptions and a few input examples; keep a fast deterministic path only for trivial commands (stop/cancel/yes/no).
2. Model pending questions as an explicit state machine (awaiting slot, awaiting confirmation, expiry/timeout, cancel words always honored), borrowing Alexa's states, with a rule that DENIED never executes.
3. Tag each tool with side-effect class (read-only, reversible, irreversible, external-send) and gate confirmation in code, per tool call, before execution.
4. Enforce a step budget, per-tool retry cap and repeated-call detector; report budget exhaustion honestly to the user.
5. Run independent read-only calls in parallel; serialize side-effecting calls.
6. Treat email/web/clipboard content as untrusted input; never let it authorize actions.
7. Persist task progress outside the context window so interrupted or long tasks can resume (Anthropic memory-tool pattern).

### Gaps
- These recommendations are the author's synthesis, not published guidance from either company.
