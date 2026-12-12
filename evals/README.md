# Flexie Evals

## One command for everything

```bash
python -m evals.full_report             # health, lint, every eval below, security, local smoke test, latency (~3-5 min)
python -m evals.full_report --tests     # + the whole pytest suite (~10-20 min more)
python -m evals.full_report --live      # + smoke cases that ask a cloud model (uses your API keys, a few tokens)
python -m evals.full_report --quick     # shorter latency benchmark
python -m evals.full_report --skip security,bench
```

It writes `evals/results/report-<timestamp>.md`, `.html` (open it in a browser) and `.json`, prints a summary, and
exits 1 when a gate fails. A **gate** is the pass/fail rule each eval already enforces; a **goal** is a target from
`docs/UPGRADE_CHECKLIST.md` Flexie does not meet yet (hard-set accuracy, block recall...). Goals are shown with the
current number so the gap stays visible, but they never fail the report.

Run it with the project environment: `.venv\Scripts\python -m evals.full_report`.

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
