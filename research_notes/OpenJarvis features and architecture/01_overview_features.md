# OpenJarvis: identity, architecture and features

## Which project is "OpenJarvis"?

### Takeaway
The prominent project is open-jarvis/OpenJarvis ("Personal AI, On Personal Devices") from Stanford (Hazy Research / Scaling Intelligence Lab). Confidence is high (~95%): it has ~20k stars, a paper, an official docs site, and the search hits for the name point to it. Several mirrors and unrelated same-name projects exist.

### Cited Findings
- Official repo is open-jarvis/OpenJarvis, Apache-2.0, created 2026-02-15, last pushed 2026-12-05, 20,303 stars, 5,001 forks, 116 open issues (GitHub API; the HTML page showed 65 issues and 51 PRs separately, so the API's 116 likely includes PRs). — [GitHub API](https://api.github.com/repos/open-jarvis/OpenJarvis); [GitHub repo](https://github.com/open-jarvis/OpenJarvis)
- Search surfaced re-uploads or forks carrying the same README under other owners (GuruNet, rposull, mneri1), and a separate PyPI package "OpenJarvisAI". These are not the original. — [search results](https://github.com/GuruNet/OpenJarvis); [PyPI OpenJarvisAI](https://pypi.org/project/OpenJarvisAI)
- Stated mission: personal AI agents that "run locally by default, calling the cloud only when truly necessary". It is part of the Intelligence Per Watt research initiative. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Paper: "OpenJarvis: Personal AI, On Personal Devices", arXiv:2605.17172, submitted 2026-05-16. Authors: Jon Saad-Falcon, Avanika Narayan, Robby Manihani, Tanvir Bhathal, Herumb Shandilya, Hakki Orhun Akengin, Gabriel Bo, Andrew Park, Matthew Hart, Caia Costello, Chuan Li, Christopher Re, Azalia Mirhoseini. — [arXiv](https://arxiv.org/abs/2605.17172)
- Project pages: [site](https://openjarvis.stanford.edu/), [docs](https://open-jarvis.github.io/OpenJarvis/), [releases](https://github.com/open-jarvis/OpenJarvis/releases), Discord linked from the site.

### Inferences
- Other "Jarvis" projects (e.g. unrelated hobby assistants) were not enumerated from sources; that candidate list is UNVERIFIED beyond the mirrors and PyPI name-alikes above.

### Gaps
- No full candidate list of other same-name projects was verified.

## Architecture overview (top-level components)

### Takeaway
Five primitives (Intelligence, Engine, Agents, Tools & Memory, Learning) expressed as a typed, editable spec. Python core with a Rust extension, web frontend and Tauri desktop app.

### Cited Findings
- The paper describes a personal AI system as a typed spec over five independently editable primitives: Intelligence, Engine, Agents, Tools & Memory, Learning. LLM-guided spec search by cloud models keeps only non-regressing edits, and the final spec runs on-device. — [arXiv](https://arxiv.org/abs/2605.17172)
- Intelligence: model catalog matched to hardware. Engine: hardware-aware inference layer (`jarvis init` detects hardware, `jarvis doctor` checks health). Agents: includes Orchestrator and lightweight Operative. Tools & Memory: native MCP and Google A2A, local semantic indexing, messaging and webhooks. Learning: `jarvis optimize` from local traces. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Source tree `src/openjarvis/` has 32 directories: a2a, agents, analytics, bench, channels, cli, connectors, core, daemon, engine, evals, intelligence, learning, mcp, memory, mining, operators, prompt, recipes, sandbox, scheduler, security, server, sessions, skills, speech, system, telemetry, templates, tools, traces, workflow; plus `sdk.py` and `_rust_bridge.py`. — [GitHub contents API](https://api.github.com/repos/open-jarvis/OpenJarvis/contents/src/openjarvis)
- Repo layout also has `rust/`, `frontend/`, `desktop/src-tauri` (Tauri), `deploy/`, `docs/`, `tests/`, `configs/`. The README has no dedicated architecture section; layout read from folder names. — [GitHub repo](https://github.com/open-jarvis/OpenJarvis)
- Docs architecture pages: Overview, Intelligence, Engine, Agents, Tools & Memory, Learning, Query Flow, Security, Design Principles. — [docs](https://open-jarvis.github.io/OpenJarvis/)
- README says it is modeled on PyTorch (shared primitives, research platform and production foundation). — [GitHub repo](https://github.com/open-jarvis/OpenJarvis)

### Inferences
- The `learning`, `traces`, `evals`, `bench` and `telemetry` directories map to the research/optimization loop; `operators`/`daemon`/`scheduler` to recurring autonomous work.

### Gaps
- Internal module-level design (query flow details) was not read; docs subpages not fetched.

## Complete feature list (as the project describes it)

### Takeaway
Local-first agent framework: 8 built-in agents, ~35 channels, many engines, MCP/A2A, memory backends, learning loop, energy telemetry, 30+ benchmark harness, security layer, CLI/GUI/desktop/OpenAI-compatible server.

### Cited Findings
- Engines: Ollama, vLLM, SGLang, llama.cpp, MLX, Exo, LiteLLM, cloud (OpenAI, Anthropic, Google) and OpenAI-compatible. v1.0.0 notes say 4 local and 5 cloud engines. — [docs](https://open-jarvis.github.io/OpenJarvis/); [release v1.0.0](https://api.github.com/repos/open-jarvis/OpenJarvis/releases?per_page=8)
- Agents: "eight built-in agent types" across on-demand, scheduled and continuous modes. Modules named in docs: simple, orchestrator, native_react, openhands, deep_research, research_loop, scheduler, morning_digest, proactive_agent, claude_code, opencode, and hybrids (archon, conductor, minions). Docs list more than eight names, so the "eight" figure vs module list is not reconciled. — [docs](https://open-jarvis.github.io/OpenJarvis/); [README](https://github.com/open-jarvis/OpenJarvis)
- Tools: web search, calculator, file read/write, code interpreter, retrieval, shell, HTTP, git, browser, PDF, image, weather, memory/knowledge tools, MCP adapter. — [docs](https://open-jarvis.github.io/OpenJarvis/)
- Memory: SQLite, BM25, dense embeddings, FAISS, ColBERT, hybrid search, knowledge graph; `jarvis memory index` / `search`. — [docs](https://open-jarvis.github.io/OpenJarvis/)
- Channels: about 35 listed in docs (Slack, Discord, Telegram, Signal, WhatsApp, Matrix, Teams, Email, Gmail, iMessage, Google Chat, etc.), plus webchat and webhook; the blog says "26+". — [docs](https://open-jarvis.github.io/OpenJarvis/); [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Skills: installable from Hermes Agent, OpenClaw or any GitHub repo, follow agentskills.io standard, optimizable and benchmarkable from traces. Seven starter presets (README names: morning digest, deep research, code assistance, scheduled monitoring, simple chat). — [README](https://github.com/open-jarvis/OpenJarvis); [release v1.0.0](https://api.github.com/repos/open-jarvis/OpenJarvis/releases?per_page=8)
- Scheduler: cron-style automation (e.g. morning briefing). — [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Learning: optimization at four layers: weights (SFT, GRPO, DPO), prompts (DSPy), agent logic (GEPA), inference engine. — [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Telemetry: energy, FLOPs, latency, dollar cost as first-class metrics; NVIDIA (NVML), AMD, Apple Silicon (powermetrics), RAPL; 50 ms sampling. — [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis); [docs](https://open-jarvis.github.io/OpenJarvis/)
- Evals: harness spanning 30+ benchmarks (e.g. GAIA, GPQA, SWE-bench, Terminal-Bench); `jarvis bench`; cost/efficiency dashboard; ENERGY leaderboard. — [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis); [docs](https://open-jarvis.github.io/OpenJarvis/)
- Security: guardrails, injection scanning, SSRF protection, taint tracking, sandboxing, rate limiting, audit logging, Data Boundary Scan. — [docs](https://open-jarvis.github.io/OpenJarvis/)
- Interfaces: CLI (`jarvis init/ask/chat/model/serve/doctor/optimize/bench/gui`), browser GUI/webchat, Tauri desktop app, OpenAI-compatible API on localhost:8000 with SSE streaming, Python SDK. — [site](https://openjarvis.stanford.edu/); [docs](https://open-jarvis.github.io/OpenJarvis/)
- Showcases: Coding Assistant, Morning Brief, Cost Savings, Discord Companion, Persistent Memory (docs also: Offline Code Reviewer). Also a `mining` / Pearl model enablement dev section (purpose not read). — [site](https://openjarvis.stanford.edu/); [docs](https://open-jarvis.github.io/OpenJarvis/)
- Reported results (self-reported): on-device specs match/exceed cloud on 4 of 8 benchmarks, within 3.2 points of best cloud on average, ~800x lower marginal API cost, 4x lower latency; local-swap of Opus 4.6 to Qwen3.5-9B loses 25-39 points on PinchBench/GAIA. IPW: local handles 88.7% of single-turn chat/reasoning queries. — [arXiv](https://arxiv.org/abs/2605.17172); [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)

### Inferences
- Skills compatibility with OpenClaw/Hermes Agent makes it a direct peer of those frameworks.

### Gaps
- Per-agent and per-channel precise behavior not verified (feature pages not fetched); numbers (8 agents, 26+/35 channels) vary by source.

## Platforms, install, hardware

### Takeaway
Windows is supported (native PowerShell installer, WSL2, and desktop .exe). Python 3.11+. Hardware minimums not published on pages read.

### Cited Findings
- Install: one-line curl script (macOS, Linux, WSL2); one-line PowerShell for native Windows; desktop installers (.exe, .dmg, .deb, .rpm, .AppImage); installers set up uv, venv, Ollama and a starter model (~3 min claimed); `pip install openjarvis` then `jarvis init`; source via `uv sync`; GUI from source needs Node.js 22+; Python 3.11+ per badges. — [README](https://github.com/open-jarvis/OpenJarvis); [blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Desktop 1.0.5 installers: macOS (Intel and Apple Silicon), Windows x64 and ARM64, Linux x64. — [releases API](https://api.github.com/repos/open-jarvis/OpenJarvis/releases?per_page=8)
- Hardware supported: Apple Silicon, NVIDIA, AMD, NPUs, CPUs; Docker and GPU images available. — [site](https://openjarvis.stanford.edu/); [docs](https://open-jarvis.github.io/OpenJarvis/)

### Gaps
- Minimum RAM/VRAM/disk: UNVERIFIED (not stated on pages read).

## Maturity, releases, limitations

### Takeaway
Young (Feb 2026) but very active and popular; v1.0.0 on 2026-05-16, desktop 1.0.5 on 2026-11-11, pushes daily.

### Cited Findings
- Releases: v1.0.0 (2026-05-16, Python package); desktop-v1.0.2 (2026-05-25); desktop-v1.0.5 (2026-11-11; fixes empty model selector, Windows OAuth URL truncation, Rust extension build, trace search index sync); rolling desktop-edge pre-release updated as late as 2026-12-04. Only the first 100k chars of the release feed were read. — [releases API](https://api.github.com/repos/open-jarvis/OpenJarvis/releases?per_page=8)
- Activity: 1,427 commits on main as shown on the repo page; last push 2026-12-05. PyPI shows 1.0.x dev builds. — [GitHub repo](https://github.com/open-jarvis/OpenJarvis); [PyPI](https://pypi.org/project/OpenJarvis/1.0.4.dev921/)
- Limitations the maintainers admit: none stated in a dedicated section. The paper itself reports local models alone underperform cloud by 25-39 points and prompt tuning closes only ~5 points, which is why learning/spec search is needed. — [arXiv](https://arxiv.org/abs/2605.17172)

### Inferences
- Desktop 1.0.5 fixes (empty model selector, OAuth truncation) suggest the desktop app and Windows path are still maturing.

### Gaps
- Latest Python package version tag, full issue themes, and Windows-specific known bugs not checked.
