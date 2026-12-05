# OpenJarvis: local models, quantization, offline, voice, efficiency, evaluation

Project identity: the Stanford (Hazy Research / Scaling Intelligence Lab) open-source framework "OpenJarvis: Personal AI, On Personal Devices", repo github.com/open-jarvis/OpenJarvis, Apache-2.0, paper arXiv:2605.17172 (submitted 2026-05-16). Not to be confused with the many unrelated "Jarvis" repos and forks (e.g. lancejames221b/openjarvis, mneri1/OpenJarvis). Research done 2026-12-05 from README, docs site, Stanford blog and the arXiv HTML. Some fetches were truncated by summarizing tools; items marked UNVERIFIED are not confirmed from primary text.

## Inference engines, per-hardware selection, local/cloud routing

### Takeaway
One `InferenceEngine` interface covers about 14 backends (Ollama, vLLM, SGLang, llama.cpp, MLX, LM Studio, Exo, Nexa, Lemonade, Uzu, Apple FM, LiteLLM, cloud). Engine choice is rule-based on detected hardware. For an NVIDIA consumer GPU such as an RTX 3050 the rule picks Ollama. Model-per-task routing is a trace-learned query-class-to-model table, and cloud is an optional fallback or teacher.

### Cited Findings
- Repo describes itself as local-first: runs on-device by default, calls cloud APIs only when necessary; installer sets up Ollama and a starter model. About 20.3k stars at fetch time. — [GitHub](https://github.com/open-jarvis/OpenJarvis)
- Five primitives: Intelligence, Engine, Agents, Tools & Memory, Learning; the system is a typed spec whose primitives can be edited independently. — [arXiv](https://arxiv.org/abs/2605.17172)
- Engine registry keys: ollama, vllm, sglang, llamacpp, mlx, lmstudio, exo, nexa, lemonade, uzu, apple_fm, afm, litellm, cloud (OpenAI, Anthropic, Google). Default ports: Ollama 11434, vLLM 8000, SGLang 30000, llama.cpp 8080, MLX 8080, LM Studio 1234. — [Engine docs](https://open-jarvis.github.io/OpenJarvis/architecture/engine/) (the page contradicts itself on the vLLM port, listing 13305 once, which is Lemonade's)
- `detect_hardware()` uses `nvidia-smi` (name, VRAM, count), `rocm-smi`, `system_profiler` (Apple), and /proc or sysctl for CPU and RAM. — [Engine docs](https://open-jarvis.github.io/OpenJarvis/architecture/engine/)
- `recommend_engine()`: no GPU -> llama.cpp; Apple GPU -> MLX; NVIDIA datacenter (A100, H100, H200, L40, A10, A30) -> vLLM, other NVIDIA -> Ollama; AMD datacenter (MI300 series) -> vLLM, other AMD -> Lemonade; other vendor -> llama.cpp. — [Engine docs](https://open-jarvis.github.io/OpenJarvis/architecture/engine/)
- Engine fallback in `get_engine`: requested key, then configured default, then any healthy engine from `discover_engines()`. — [Engine docs](https://open-jarvis.github.io/OpenJarvis/architecture/engine/)
- `jarvis init` detects hardware and recommends engine and model config; `jarvis doctor` checks health; a unified model catalog selects models that fit the hardware based on the requested capability. Selection criteria are not documented in detail. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis), [docs](https://open-jarvis.github.io/OpenJarvis/)
- Routing policies: `heuristic` (static rules; urgency > 0.8 checked first; short query < 50 chars, long > 500), `learned` (TraceDrivenPolicy: query-class-to-model map from traces, composite score 60% success + 40% feedback, min_samples 5, online switch when feedback > 0.7), `sft` (maps each query class to its best-scoring model, not weight training), `grpo` (stub raising NotImplementedError). Heuristic reward weights: latency 0.4, cost 0.3, efficiency 0.3; normalization 30 s and $0.01. — [Learning docs](https://open-jarvis.github.io/OpenJarvis/architecture/learning/)
- In the paper's headline local configurations cloud-as-tool is disabled and inference is fully on-device; cloud frontier models are used only as the optimizer/teacher during spec search. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Tool-call normalization: every provider format is flattened to `{id, name, arguments}`. vLLM/OpenAI-compatible base retries without `tools` on HTTP 400. — [Engine docs](https://open-jarvis.github.io/OpenJarvis/architecture/engine/)
- API surface: Python SDK, CLI, `jarvis serve` OpenAI-compatible server, desktop app; MCP for tools and Google A2A for agent-to-agent. — [docs](https://open-jarvis.github.io/OpenJarvis/), [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)

### Inferences
- A Ryzen/RTX 3050 4 GB Windows machine would be classed "NVIDIA non-datacenter" and get Ollama (llama.cpp underneath, GGUF). Note `detect_hardware` reads /proc and sysctl; Windows CPU/RAM detection is not documented (UNVERIFIED).
- Learned routing is a lookup table over query classes, so it is cheap and implementable in any assistant (success-rate + feedback per class).

### Gaps
- Exact model-per-hardware recommendation table (which model for how much VRAM) was not found; engine docs cover only engine choice.
- No documented local-vs-cloud escalation rule (confidence threshold) beyond the heuristic/learned policies.

## Models, sizes, quantization, tool-calling reliability

### Takeaway
Paper evaluates 11 local models from Qwen3.5, Nemotron, Gemma4 and Granite; the small ones are Qwen3.5-4B and 9B and Gemma4-E4B at FP16 via Ollama. Quantization is barely studied (FP8 for big models, FP16 for small); Q4/Q8 are only mentioned as possible edits. Small-model tool calling is weak on ToolCall-15 (28-62%).

### Cited Findings
- 11 local models, 4 families (Qwen3.5, Nemotron, Gemma4, Granite); best local model Qwen3.5-122B with 80.3% average vs Claude Opus 4.6 at 83.5%, a 3.2 pp gap. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Quantization: Qwen3.5-9B and -4B FP16; Gemma4-E4B FP16 via Ollama (consumer spec on Mac Mini M4 24 GB); Qwen3.5-27B, -122B, Nemotron-Super-120B FP8 (vLLM on H100 80 GB). Q4 and Q8 appear only as example edits, not tested configurations. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- ToolCall-15 (15 single-turn scenarios, pass/partial/fail): Nemotron-Super-120B 63.0%, Qwen3.5-35B and -122B 60.0%, Qwen3.5-9B and -27B 53.3%, Granite 3.3 8B 49.0%, Granite 4.0 H-Small 42.0%, Gemma4-E4B and -26B 28.0%. After spec search: Qwen3.5-4B 46.7 -> 54.1, 9B 53.3 -> 62.5, Gemma4-E4B 28.0 -> 35.2. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Qwen3.5-9B (FP16) averages 67.4% across the 8 benchmarks (96.8% PinchBench, 77.1% tau-Bench V2). Gemma4-E4B averages 50.1%. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Swapping Opus 4.6 for Qwen3.5-9B inside existing stacks drops accuracy 24.8-38.8 pp (OpenClaw PinchBench 96.0 -> 62.3, GAIA 58.0 -> 19.2; Hermes Agent 93.5 -> 68.7, GAIA 55.1 -> 22.4). OpenJarvis spec on Qwen3.5-9B: PinchBench 88.4, GAIA 41.5 (OpenClaw harness); 87.9 and 40.8 (Hermes). Search-optimized 9B reaches PinchBench 100%, LiveCodeBench 83%, LiveResearchBench 91%. — [arXiv HTML](https://arxiv.org/html/2605.17172), [arXiv abs](https://arxiv.org/abs/2605.17172)
- Stanford blog names model families Qwen, GPT-OSS, Gemma, Granite, GLM, Kimi. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)
- Local matches or beats cloud on 4 of 8 benchmarks (ToolCall-15, PinchBench, LiveCodeBench, tau-Bench V2); gaps remain on GAIA, tau2-Bench Telecom, DeepResearchBench. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Paper caveats: PinchBench saturates, 5 runs gives limited precision under about 5 pp, GPT-5-mini judge may favor GPT outputs, some cloud baselines low due to incomplete tool integration, single-machine results. — [arXiv HTML](https://arxiv.org/html/2605.17172)

### Inferences
- Nothing in the paper tests a 4 GB-VRAM card or Q4 GGUF of a 4B-9B model. A 9B at FP16 (~18 GB) cannot fit an RTX 3050 4 GB; the closest evidence for that machine is Qwen3.5-4B / Gemma4-E4B behaviour, and those would need Q4-class quantization (untested by the paper).
- Even the best small-model tool-call score is about 54-62%, so a validator/retry layer is justified for a small local model.

### Gaps
- No Q4/GGUF accuracy or tool-call numbers from OpenJarvis.
- Paper's RTX 3050-class or Windows results: none found.

## Fine-tuning, distillation, learning from traces

### Takeaway
Learning is mostly harness optimization via cloud-teacher-guided "spec search", with weights edits (GRPO/SFT/LoRA) only a minority of accepted edits (16-44%). Data comes from public agentic datasets, teacher traces and user-approved scrubbed traces.

### Cited Findings
- Spec search: frontier models propose edits to the spec; an edit is accepted only if it improves its target failure cluster and no other cluster regresses by more than epsilon = 1%; stops after 5 stagnant sessions. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Intelligence edits use GRPO with composite reward accuracy 0.5, energy 0.1, latency 0.1, cost 0.3. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Training data: GeneralThoughtArchive, ToolScale, synthetic teacher traces for weak query classes, user-approved scrubbed traces. Baselines: SFT, LoRA (strongest single-primitive baseline), DSPy/SIMBA, GEPA. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Spec search is 7.1-10.9x cheaper than LoRA and gains 1.1-8.8 pp over it; weight updates are 16-44% of accepted edits, rest hit Engine, Agent, Tool fields. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Trace scrubbing: same sensitive-data scanner as the Tools boundary (PII, credentials, user patterns); users choose eligible categories; sensitive connectors excluded by default; a larger local model can replace the cloud teacher. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Traces: SQLite `~/.openjarvis/traces.db`, step types ROUTE, RETRIEVE, GENERATE, TOOL_CALL, RESPOND. Spec-search loop: Trigger, Diagnose, Plan, Execute, Record. LoRA appears in docs only as a v2 "manual" risk tier never auto-applied; the shipped SFT/GRPO routing paths update a lookup table, not weights. — [Learning docs](https://open-jarvis.github.io/OpenJarvis/architecture/learning/)
- Docs list `sft_trainer`, `lora`, `grpo_trainer` modules and optimizers DSPy, GEPA, ACE; CLI `jarvis optimize` (e.g. `jarvis optimize skills` from trace history). — [docs](https://open-jarvis.github.io/OpenJarvis/), [GitHub](https://github.com/open-jarvis/OpenJarvis)

### Inferences
- Docs and paper differ in emphasis: paper reports GRPO/LoRA experiments, docs mark GRPO routing as a stub. Treat in-product weight training as not production-ready (UNVERIFIED beyond docs).
- Cheapest transferable idea: trace-driven failure clustering and gated prompt/tool-description edits, no GPU training.

### Gaps
- LoRA/GRPO hardware requirements, rank, LR, and dataset sizes not found.

## Offline behaviour

### Takeaway
Docs state all core functionality works with no network and cloud APIs are optional. No itemized list of what breaks offline was found.

### Cited Findings
- "All core functionality works without a network connection. Cloud APIs are optional." Quickstart starts Ollama with a local model and UI at localhost:5173; `jarvis serve` exposes an OpenAI-compatible API. — [docs](https://open-jarvis.github.io/OpenJarvis/)
- Learning uses local traces that stay on-device; spec search itself uses a cloud teacher unless a local model is substituted. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis), [arXiv HTML](https://arxiv.org/html/2605.17172)
- Cloud-backed pieces exist as options: OpenAI/Deepgram STT, OpenAI/ElevenLabs/Cartesia TTS, cloud engines. — [docs](https://open-jarvis.github.io/OpenJarvis/)

### Inferences
- Web search, email, channel connectors, and cloud STT/TTS inherently need network; initial model pulls need network.

### Gaps
- No explicit offline-vs-online capability matrix.

## Voice

### Takeaway
Speech modules exist with local and cloud options, but I found no OpenJarvis documentation of a wake word or latency numbers.

### Cited Findings
- STT: Faster-Whisper (local), OpenAI Whisper, Deepgram; TTS: Kokoro (local), OpenAI TTS, ElevenLabs, Cartesia; plus a voice I/O module. — [docs](https://open-jarvis.github.io/OpenJarvis/)
- Faster-Whisper backend is CTranslate2-based; defaults "base" model, auto device, float16 compute. — [API reference](https://open-jarvis.github.io/OpenJarvis/api-reference/openjarvis/speech/faster_whisper)
- `morning_digest` agent produces a daily briefing with TTS audio. — [GitHub](https://github.com/open-jarvis/OpenJarvis)

### Inferences
- Faster-Whisper + Kokoro is a fully local stack, matching what Flexie would use; latency must be measured locally.

### Gaps
- Wake word: not found (the dedicated speech docs URL I guessed returned 404). Voice latency: not found. A third-party fork (lancejames221b/openjarvis, not the Stanford project) mentions about 4.5 GB VRAM for its voice pipeline; not applicable.

## Efficiency, energy, cost, evaluation harness

### Takeaway
Energy, FLOPs, latency and dollar cost are first-class alongside accuracy. Telemetry samples vendor power APIs at 50 ms. Paper reports about 800x lower marginal API cost, 4x lower agentic latency, 1-20x lower energy.

### Cited Findings
- Telemetry: NVIDIA via NVML, AMD, Apple `powermetrics`, Intel RAPL, sampled every 50 ms; `jarvis bench` reports latency, throughput, energy per query. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis), [docs](https://open-jarvis.github.io/OpenJarvis/)
- `jarvis bench run` with `-n` samples (default 10), `-b latency|throughput`, `-m`, `-e`, `--json`, `-o` JSONL. Latency: mean/p50/p95/min/max; throughput: tokens/s. Doc's typical ranges: 5-20 tok/s CPU-only, 30-100 consumer GPU, 100-500+ datacenter (the example outputs on that page are samples, not measurements). — [Benchmarks docs](https://open-jarvis.github.io/OpenJarvis/user-guide/benchmarks/)
- Paper Table 8 (batch 1, 32K input + 4K output): Qwen3.5-9B 27,175 J on Mac Mini M4 and 20,191 J on Radeon RX 9070 XT; Gemma4-E4B 11,744 J (Mac Mini), 8,681 J (Radeon); Qwen3.5-35B-A3B 5,210 J on RTX 6000 Pro at 386 tok/s; Qwen3.5-9B on Mac Mini 9.5 tok/s, prefill 89,912 ms. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Cost: Opus about $0.009/query vs roughly a thousandth of a cent local; about 800x lower marginal cost, 4x lower end-to-end latency for agentic workloads (single-shot prompts can favor cloud); energy 1-20x lower (cloud energy estimated, local measured). — [arXiv HTML](https://arxiv.org/html/2605.17172), [arXiv abs](https://arxiv.org/abs/2605.17172)
- Eval harness: 30+ benchmarks in the evals package (GAIA, GPQA, SWE-bench, Terminal-Bench among them); paper uses 8 benchmarks, 508 tasks, 5 runs (PinchBench, GAIA, ToolCall-15, LiveCodeBench, tau-Bench V2, tau2-Bench Telecom, DeepResearchBench, LiveResearchBench per the text). Results can go to W&B or Google Sheets. Public leaderboard. — [docs](https://open-jarvis.github.io/OpenJarvis/), [arXiv HTML](https://arxiv.org/html/2605.17172)
- Related Intelligence Per Watt study (authors' prior work): local models handle 88.7% of single-turn chat/reasoning queries at interactive latency; intelligence efficiency up 5.3x 2023-2025. — [Stanford blog](https://scalingintelligence.stanford.edu/blogs/openjarvis)

### Inferences
- Prefill dominates on small hardware (90 s on M4 for 32K context), so on a 4 GB GPU context length is the key efficiency lever.
- The only directly reusable measurement idea: per-query joules, dollars, p50/p95 latency logged with accuracy.

### Gaps
- No numbers for NVIDIA RTX-30 laptop GPUs; 7 hardware platforms reported but only a few rows seen (appendix partly truncated).

## Failure modes and mitigations with small local models

### Takeaway
Failures stem from a stack tuned for cloud models (skipped tool calls, weak multi-hop reasoning); mitigation is gated, regression-checked edits to prompts, tool descriptions, agent loop and engine settings. No constrained decoding or grammar validators were found.

### Cited Findings
- Monolithic stacks break because prompts, tool descriptions, memory and runtime were tuned for the cloud model; example: student skips the calendar tool on multi-hop questions. Failure clusters: retrieval (Tool edits), reasoning (Intelligence edits), control-flow (Agent edits), efficiency-bound (Engine edits). — [arXiv HTML](https://arxiv.org/html/2605.17172)
- GAIA-style deep reasoning exceeds a 9B model regardless of configuration. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Gate: reject edits that regress other clusters by more than 1%, roll back. Multi-primitive editing beats single-primitive. — [arXiv HTML](https://arxiv.org/html/2605.17172)
- Runtime mitigations seen in code docs: engine health fallback, retry-without-tools on HTTP 400, risk-tiered learning actions. — [Engine docs](https://open-jarvis.github.io/OpenJarvis/architecture/engine/), [Learning docs](https://open-jarvis.github.io/OpenJarvis/architecture/learning/)

### Inferences
- Failure-cluster-gated optimization is the main mitigation; for Flexie, add schema validation and constrained decoding on top (not provided by OpenJarvis as far as found).

### Gaps
- No evidence of grammar/JSON-constrained decoding in OpenJarvis; source-code level check (repo files) was not done, so absence is UNVERIFIED.
