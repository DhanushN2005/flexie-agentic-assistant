# Flexie Evals

## One command for everything

```bash
python -m evals.full_report                     # --level quick (default): ~3-5 min
python -m evals.full_report --level standard    # + all tests with per-module coverage, latency, stress: ~15-25 min
python -m evals.full_report --level stress      # + long soak (1,000 commands) and 10,000-fact memory: ~30-40 min
python -m evals.full_report --live              # any level: + features / smoke cases that need the internet or AI
python -m evals.full_report --skip security,bench
```

| Level | What it checks |
|---|---|
| quick | health check, lint, **module import sweep**, **feature matrix** (every capability, offline sandbox), routing, paraphrase, agent, hard-set, injection and learning evals, security, live smoke test |
| standard | quick + the whole pytest suite **with coverage per module**, latency benchmark, **stress and resilience** |
| stress | standard, with the stress test at its long setting |

It writes `evals/results/report-<timestamp>.md`, `.html` (open it in a browser: feature table, coverage bars,
RAM / thread / latency charts) and `.json`, prints a summary and a numbered **"What to add next"** list built from
the findings, and exits 1 when a gate fails. A **gate** is a pass/fail rule a check enforces; a **goal** is a target
from `docs/UPGRADE_CHECKLIST.md` Flexie does not meet yet. Goals are shown with the current number, never failed on.

Run it with the project environment: `.venv\Scripts\python -m evals.full_report`. Close other heavy programs for
the stress level; it stops a phase early (and says so) when less than 700 MB of RAM is free.

### The sandbox: how features are tested without touching your PC

The feature matrix, module sweep and stress test run in a throwaway copy of Flexie (`evals/sandbox.py`): its own
home, Documents, AppData and data folder; no databases, memories, logs or keys are copied (keys only with `--live`).
Inside it every way Flexie acts on the machine is replaced by a recorder: starting programs, opening files and web
pages, Playwright, killing processes, Windows lock / shutdown / sleep / keyboard / mouse / window calls, keyboard and
mouse libraries, the clipboard, volume / brightness / power helpers, sending mail, and (offline) the network. A
result such as "ran; would set volume to 40" means Flexie *decided* to do it; nothing happened. Irreversible and
sending features must ask first: the test answers "no" and checks that nothing ran. The guards have their own tests
(`tests/test_eval_sandbox.py`); a new kind of side effect in Flexie needs a guard there.

| Check | Command | What a result means |
|---|---|---|
| Feature matrix | `python -m evals.feature_matrix [--live] [--only a,b]` | pass: worked (or asked first when it must) / warn: its example phrase went elsewhere, or a catalogue label is wrong / fail: crashed, hung, no answer, or acted without asking / skip: no example phrase, needs internet (offline run), or not safe to run |
| Module health | `python -m evals.module_health` | every module imports; slow imports listed |
| Coverage | `python -m evals.module_health --coverage results/coverage-*.json` | lines covered by tests, per package and the least-tested large files |
| Stress | `python -m evals.stress_run [--level quick/standard/stress]` | soak (latency over time, RAM growth after warm-up), burst on the real worker + "stop", memory store scale, resilience (AI crash, all providers down, internet down, damaged database, huge input) |

## The individual checks

Small, deterministic harnesses (no network, no real model unless noted) for routing correctness, agent behaviour
around the model, safety, latency and regressions. Run them before and after any router, permission, planner or
memory change. CI also runs them (`.github/workflows/ci.yml`, with pytest and ruff).

| Command | What it checks | Gate | Tasks |
|---|---|---|---|
| `python -m core.doctor` | Packages, microphone, voice, keys, Ollama, hardware, ports | no failed check | live machine |
| `python -m evals.run` | Which intent the regex router picks | accuracy >= 0.9 | `tasks/routing.jsonl` (187) |
| `python -m evals.paraphrase_run` | Loose phrasings: wrong-but-confident routes (would act wrongly) | wrong-confident <= 3% | `tasks/paraphrase.jsonl` (59) |
| `python -m evals.agent_run` | The agent *around* the model: plan sanitising, permissions, budgets/loop guard, confirmations, taint, forgetting, usage, wording | 100% | `tasks/agent.jsonl` (59) |
| `python -m evals.hard_eval_run` | 200 hand-written phrases never trained on: act / ask / plan / chat / block | report only (goals) | `tasks/hard_eval.jsonl` |
| `python -m evals.injection_run` | Prompt-injection scanner on the held-out SentinelLayer red-team set; benign false positives | report | `--data <datasets folder>` |
| `python -m evals.learning_eval` | "No, I meant X" corrections: learned, capped below authoritative, no leaks to unrelated phrases | all 31 | `tasks/learning_corrections.jsonl` |
| `python -m evals.smoke_run [--live]` | The real orchestrator (no mic/UI) on harmless commands: answers, refusal of an override attempt, a missing-file delete, startup time, idle RAM and CPU | all cases | built in |
| `python -m evals.bench [--quick]` | Speed of the deterministic stack plus the quality gates; writes `results/bench-<timestamp>.json` and `.md` | none | both task files |
| `python -m evals.model_bakeoff <model>` | A local Ollama model as the agent brain (accuracy, latency) | report | `tasks/paraphrase.jsonl` |
| `python -m evals.translator_shadow_report` | What the local translator would have done next to the keyword router (`FLEXIE_TRANSLATOR=shadow`) | report | your shadow log |

```bash
python -m evals.run                          # default pass threshold 0.9
python -m evals.run --min-accuracy 0.95
python -m evals.run --tasks evals/tasks/routing.jsonl --output /tmp/routing.jsonl
python -m evals.agent_run --min-pass 1.0
python -m evals.bench
```

`evals.run` exits non-zero when accuracy is below `--min-accuracy` (default **0.9**) and
also when the task file is empty. Results are written to `evals/results/` (git-ignored).

## Task formats

`evals/tasks/routing.jsonl`, one object per line:

```json
{"task_id": "route-001", "query": "open chrome", "expected": "app_op"}
```

`evals/tasks/agent.jsonl` holds the agent-level cases (see `evals/agent_run.py` for the
supported `kind` values); blank lines and `#` comment lines are ignored by both loaders.

## Adding tasks

Use real commands from the README or from user transcripts. Every routing bug
fixed should get a permanent task so it cannot regress silently. The routing set covers
typos, ambiguous phrasing, negatives (sentences that must *not* trigger an action) and
questions about Flexie itself (`awareness`). Note that part of the set was written from
outputs the router already produced, so a 100% score is an upper bound, not a guarantee
for unseen phrasing.

## What these do not measure

Real-model plan quality, tool-selection accuracy or task success on open-ended requests (only the smoke test's few
`--live` cases call a model); real voice latency from microphone to first spoken word; desktop automation and the
browser extension. Apart from `smoke_run` and `model_bakeoff`, everything here uses a fake model and stub tool bodies.
The latest numbers are in the newest `evals/results/report-*.html`.
