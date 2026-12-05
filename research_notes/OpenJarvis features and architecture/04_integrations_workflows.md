# OpenJarvis integrations and real-world task capabilities

Project identity: OpenJarvis is the Stanford (Hazy Research / Scaling Intelligence Lab) Apache-2.0 local-first personal AI agent framework, repo github.com/open-jarvis/OpenJarvis, docs open-jarvis.github.io/OpenJarvis, paper arXiv 2605.17172 — [GitHub](https://github.com/open-jarvis/OpenJarvis), [search summary](https://scalingintelligence.stanford.edu/blogs/openjarvis). Several forks (rposull, GuruNet) exist and are not authoritative. Method note: docs pages were read via a summarising fetch tool; raw source files were read for gmail.py, oauth.py, browser.py, gcalendar.py, approval_store.py, proactive_tools.py. Source "main" branch state fetched 2026-12-05.

## Email (read, search, summarise, draft, send with confirmation)

### Takeaway
Email is read/search-oriented: a Gmail REST connector (plus IMAP and Outlook connectors) ingests mail into a local index, and a local LLM summarises it in the morning digest. Sending and drafting Gmail are NOT implemented in the connector; delete/archive exist, gated by a proactive approval store. No quote/signature stripping.

### Cited Findings
- Connector files exist for Gmail (`gmail.py`), Gmail IMAP, generic IMAP, and Outlook — [connectors dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/connectors)
- Gmail fetch: Gmail REST API; `sync()` pages `messages.list` then `messages.get format=full`; query from `after:<epoch>` plus extra query; no default category filter so sent mail is included; retries with backoff on 429/rate-limit 403; one token refresh on 401 — [gmail.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/gmail.py)
- Body cleaning: prefers text/plain, falls back to text/html via an HTML text extractor (skips script/style/head, newlines at block tags, collapses whitespace). No handling of quoted replies or signatures. Attachments not fetched — [gmail.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/gmail.py)
- Write ops in the Gmail connector are only `delete_message` (trash) and `archive_message`; send and draft not supported; MCP specs declared for search, get thread, list unread — [gmail.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/gmail.py)
- Confirmation: `ApprovalStore` (SQLite) holds proposed proactive actions with risk tiers (trivial/low/medium/high), 24h TTL, remembered always_approve/always_deny. Built-in executors: email delete/archive, SMS send, calendar accept/decline, SMS draft (draft only surfaces text). Users reply e.g. "<12-hex-id> yes" — [approval_store.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/approval_store.py), [proactive_tools.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/proactive_tools.py)
- Summarisation: morning digest has a local LLM (example Qwen3.5 9B via Ollama) turn collected data into a spoken narrative guided by a persona prompt; docs describe no other cleaning/filtering step — [morning digest](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/)
- Cloud TTS (Cartesia default, OpenAI, ElevenLabs; Kokoro local) sends the narrative, which may contain personal data, to the provider — [morning digest](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/)
- Open issue #1266: Outlook connector UI asks for Client ID/Secret while backend uses IMAP app password — [issues](https://github.com/open-jarvis/OpenJarvis/issues)
- Scheduled-monitor docs: no dedicated email connector; inbox example depends on already-indexed documents — [scheduled monitor](https://open-jarvis.github.io/OpenJarvis/user-guide/scheduled-monitor/)
- Separately, an "email" messaging channel exists using SMTP/IMAP with email credentials — [channels](https://open-jarvis.github.io/OpenJarvis/user-guide/channels/)

### Inferences
- User-facing "draft then send with confirmation" for email is not a shipped capability; the approval framework could support it but no send executor for email is listed.
- Gmail connector appears partly stubbed (empty client_id placeholder, callback stores code as token per the fetch summary), so the real OAuth path is likely in oauth.py/google_auth.py; treat gmail.py details as possibly stale.

### Gaps
- Exact Gmail scopes granted (docs/oauth.py say Gmail "modify"; gmail.py defines readonly constant) — conflicting.
- Whether any MCP/skill path sends email: not found.

## Calendar / scheduling / video meetings

### Takeaway
Google Calendar and Apple Calendar connectors exist; Google one is essentially read plus accept/decline. No event creation and no Google Meet support found in code.

### Cited Findings
- One Google OAuth (`jarvis connect gdrive`) covers Gmail, Calendar, Tasks (docs also say Contacts, Drive) — [README](https://github.com/open-jarvis/OpenJarvis), [morning digest](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/)
- OAuth: loopback flow, local HTTP server on 127.0.0.1:8789 `/callback` (8888 Spotify), 120s wait; user pastes `client_id:client_secret` (bring-your-own Google client). Google scopes: openid, email, profile, Drive read-only, Calendar read/write, Contacts read-only, Gmail modify, Tasks read-only — [oauth.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/oauth.py), [morning digest](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/)
- Token storage: JSON files in `~/.openjarvis/connectors/` (access_token, refresh_token, client_id, client_secret in plaintext JSON); docstring claims 0o600 permissions, not verified — [oauth.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/oauth.py)
- Google tokens expire after 1h and refresh on next use per docs; code-level only Google has refresh logic, not automatically called in oauth.py — [morning digest](https://open-jarvis.github.io/OpenJarvis/user-guide/morning-digest/); [oauth.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/oauth.py)
- gcalendar.py: Calendar API v3 (calendarList.list, events.list/get/patch); only writes are accept_event/decline_event; no create-event; never reads conference data, so no Google Meet — [gcalendar.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/connectors/gcalendar.py)
- Apple Calendar tool exists; issue #1423 fixes missing recurring events — [tools dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/tools), [issues](https://github.com/open-jarvis/OpenJarvis/issues)

### Inferences
- Scheduling meetings / sending Meet invites is not supported out of the box.

### Gaps
- Whether other skills/MCP servers add calendar creation: not checked.

## Messaging channels, UIs, remote control and security

### Takeaway
Very broad channel list (27 registry entries) but thin docs and thin security; no pairing/allowlist documented. Desktop (Tauri) and browser UI exist; no native mobile app found. Remote PC control is via channel->agent with tools (shell_exec etc.), secured only by channel credentials and capability policies that are opt-in in the personal profile.

### Cited Findings
- 27 channels: SendBlue (iMessage/SMS), Telegram, Discord, Slack, WhatsApp Business, WhatsApp Baileys, Webhook, Email, Signal (signal-cli), Google Chat, IRC, WebChat, Teams, Matrix, Mattermost, Feishu, BlueBubbles, LINE, Viber, Messenger, Reddit, Mastodon, XMPP, Rocket.Chat, Zulip, Twitch, Nostr. Each subclasses BaseChannel, registered via ChannelRegistry; disabled by default; config in `~/.openjarvis/config.toml` — [channels](https://open-jarvis.github.io/OpenJarvis/user-guide/channels/)
- Only SendBlue, WhatsApp Baileys have dedicated setup docs; SendBlue needs tunnel (ngrok) and optional webhook_secret; Baileys uses Node 22+ bridge with QR login — [channels](https://open-jarvis.github.io/OpenJarvis/user-guide/channels/)
- Docs describe no allowlists/pairing; credentials in plaintext config examples; `/v1/channels/*` shows no auth requirement — [channels](https://open-jarvis.github.io/OpenJarvis/user-guide/channels/) (summariser's reading; treat as indicative)
- Roadmap shipped: SendBlue iMessage/SMS, Slack Socket Mode, desktop/browser Interact tab. Known limits: WhatsApp Baileys blocked (405s), Signal send-only, channel auto-restore not robust, Slack mrkdwn only — [roadmap](https://open-jarvis.github.io/OpenJarvis/development/roadmap/)
- Issues: #1422/#1421 request sender allow-list for WhatsApp Baileys (so none exists); #1396 desktop Tauri commands call /v1/* without Bearer key — [issues](https://github.com/open-jarvis/OpenJarvis/issues)
- Security features: GuardrailsEngine (secrets/PII scan; warn/redact/block; streaming output not blockable); capability policies (shared/server profiles default-deny; code exec, file write, channel send, scheduling need grants; personal profile opt-in); `enforce_tool_confirmation` "not currently enforced"; regex scanners — [security](https://open-jarvis.github.io/OpenJarvis/user-guide/security/)
- Security module has audit, injection_scanner, ssrf, taint, subprocess_sandbox, signing, rate_limiter files — [security dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/security)
- Channel tools `channel_send/list/status` and 5 scheduler tools available to agents — [tools](https://open-jarvis.github.io/OpenJarvis/user-guide/tools/)
- Installers: desktop (.exe, .dmg, .deb, .rpm, .AppImage), CLI — [README](https://github.com/open-jarvis/OpenJarvis)

### Inferences
- Remote control = messaging a channel-bound agent that has shell/file tools; auth model is "whoever can message the bot" unless user configures capability policy. Strongly suggests weaker security than a pairing/token model.

### Gaps
- Mobile app/PWA: none found (UNVERIFIED absence). Remote desktop/PC control (screen, mouse) beyond shell/browser: not found.

## Coding and project building

### Takeaway
No delegation to external coding agents (Claude Code, Codex, opencode, Gemini CLI) found. Coding is done by in-house agents (code-assistant preset, native_openhands CodeAct) with shell/file tools. No project scaffolding, editor launch, requirements-gathering, or preview workflow documented.

### Cited Findings
- Code assistant: local orchestrator with code_interpreter, file_read, file_write, shell_exec, web_search, think, calculator; default qwen3.5:9b; docs do not describe delegation to other coding agents — [code assistant](https://open-jarvis.github.io/OpenJarvis/user-guide/code-assistant/)
- Limitations: shell_exec runs with user permissions; confirmation for destructive commands only in interactive `jarvis chat`; 9b suited to single-file tasks, multi-file refactors need larger model; can loop; timeout on long code — [code assistant](https://open-jarvis.github.io/OpenJarvis/user-guide/code-assistant/)
- `native_openhands` (CodeAct) generates/executes Python; sandboxed agent runs in Docker/Podman; also git_tool, apply_patch, docker_shell_exec tools exist — [README](https://github.com/open-jarvis/OpenJarvis), [tools dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/tools)
- Issue #1373: macOS desktop shell_exec confirmation callback unavailable in managed agents — [issues](https://github.com/open-jarvis/OpenJarvis/issues)

### Gaps
- Search of web found no Claude Code/Codex delegation; not exhaustively grepped in source. UNVERIFIED absence.

## Scheduled, background, proactive; browser; file and system control

### Takeaway
Cron scheduler, tick-based operators, and approval-based proactive tools exist but have maturity problems. Browser via Playwright headless Chromium. File/shell tools exist with weak default gating.

### Cited Findings
- Scheduler: cron expressions trigger agent runs; `jarvis scheduler start` daemon must be running; operative agent keeps memory across runs; examples daily inbox review, research tracking, weekly status — [scheduled monitor](https://open-jarvis.github.io/OpenJarvis/user-guide/scheduled-monitor/)
- Issue #1363 (P0): task scheduler never runs tasks (startup, dry-run CLI, timezone bugs) — [issues](https://github.com/open-jarvis/OpenJarvis/issues)
- Agents: scheduled morning_digest; continuous monitor_operative, operative; on-demand deep_research, orchestrator, native_react, native_openhands, simple — [README](https://github.com/open-jarvis/OpenJarvis)
- Roadmap limits: operator `metrics` not collected, `required_capabilities` not enforced, tick design needs hardening — [roadmap](https://open-jarvis.github.io/OpenJarvis/development/roadmap/)
- Browser: Playwright sync API headless Chromium; navigate/click/type/screenshot/extract; SSRF check on navigate only; outputs capped 5k/10k chars; an accessibility-tree module (browser_axtree.py) exists — [browser.py](https://raw.githubusercontent.com/open-jarvis/OpenJarvis/main/src/openjarvis/tools/browser.py), [tools dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/tools)
- File tools: file_read (allowed_dirs optional, 1MB, UTF-8), file_write, shell_exec, http_request with SSRF protection, pdf/image/audio tools — [tools](https://open-jarvis.github.io/OpenJarvis/user-guide/tools/), [tools dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/tools)
- Other connectors: Slack, WhatsApp, iMessage, Notion, Obsidian, Apple Notes, Dropbox, Drive, Contacts, Tasks, Oura, Strava, Apple Health, Spotify, Apple Music, HackerNews, RSS, GitHub notifications, Granola, weather — [connectors dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis/connectors)

### Gaps
- Desktop GUI automation (screen control): not found.

## Multi-step tasks and documented limitations

### Takeaway
Documented complex workflows are the morning digest (multi-source gather -> narrate -> TTS), deep research (multi-hop with citations), and monitors. Limits center on small local models and loops.

### Cited Findings
- deep_research does multi-hop research with citations across web and local docs; presets: morning-digest-*, deep-research, code-assistant, scheduled-monitor, chat-simple — [README](https://github.com/open-jarvis/OpenJarvis)
- Agents may use all 20 turns; monitor temperature should be <=0.3; memory growth needs clearing — [scheduled monitor](https://open-jarvis.github.io/OpenJarvis/user-guide/scheduled-monitor/)
- Source tree includes workflow, a2a, operators, recipes, sandbox modules — [src dir](https://github.com/open-jarvis/OpenJarvis/tree/main/src/openjarvis)

### Gaps
- No end-to-end multi-app workflow examples (e.g., email -> calendar -> reply) found in docs.

## Plugin / extension ecosystem

### Takeaway
Skills (agentskills.io-style) are the main extension path, importable from Hermes Agent, OpenClaw, or any GitHub repo; plus MCP adapter. Plugin ecosystem is a roadmap item.

### Cited Findings
- Skill = dir with skill.toml and/or SKILL.md; exposed as tools; install/sync via `jarvis skill install|sync|search|discover`; Hermes ~150 skills; trust tiers (bundled, Ed25519-signed indexed, SHA256-only GitHub, workspace); declared capabilities enforced; scripts/ off by default — [skills](https://open-jarvis.github.io/OpenJarvis/user-guide/skills/)
- `mcp_adapter` bridges external MCP servers; remote MCP tools require `tool:invoke` capability — [tools](https://open-jarvis.github.io/OpenJarvis/user-guide/tools/), [security](https://open-jarvis.github.io/OpenJarvis/user-guide/security/)
- Roadmap lists a plugin ecosystem as current focus — [roadmap](https://open-jarvis.github.io/OpenJarvis/development/roadmap/)

### Gaps
- Community integration counts beyond Hermes/OpenClaw: not found; Discord/X community links only.
