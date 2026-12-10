# Training data sources (Flexie Laya + translator)

| Source | What | Licence | Used for |
|---|---|---|---|
| Template families (`templates.py`, `templates2.py`) | slot-filled commands, kept only if the keyword router maps them to the stated intent | project | all action intents |
| Paraphrases and extra phrases generated with a cloud LLM via Groq (`make_dataset.py`, `make_extra*.py`) | invented phrases only, no user data | synthetic | paraphrases, chat, ask, plan, inject, agent_task |
| Hand-written phrases (`claude_phrases.py`, `clean_data.py` additions) | written by Claude (Anthropic) for thin intents | synthetic | 30 thin intents, list_reminders, status, youtube, system-prompt extraction |
| CLINC150 "plus" (Larson et al., 2019, `clinc/clinc_oos`) | human-written assistant requests, mapped to Flexie intents; out-of-scope and small talk as chat | CC-BY-3.0, attribution required | Laya rows only for actions (`laya_only`), chat for the translator |
| deepset/prompt-injections | English rows only: label 1 as inject, label 0 questions as chat | Apache-2.0 | block class and benign chat |
| Hand-written evaluation sets (`evals/tasks/hard_eval.jsonl`, `paraphrase.jsonl`) | test only, never trained on | project | evaluation |

Not used: MASSIVE (data not distributed as plain files, loader script not run), xTRam1/safe-guard-prompt-injection (no licence stated), Kaggle sets (need login).
Your own commands (`training/data_private/`, git-ignored) are not included unless you decide so.

Attribution: "CLINC150: Larson et al., An Evaluation Dataset for Intent Classification and Out-of-Scope Prediction, EMNLP 2019 (CC-BY-3.0)."

## Final build (Dec 6, 2026)
- **Two authors, merged per command.** Groq (`qwen/qwen3.8-27b`) wrote the bulk of the paraphrases (350 of the 432 second-batch commands); Claude wrote the rest by hand (`claude_paraphrase2.py`, 82 commands, wording pools applied to each slot value) plus the thin-intent sets (`claude_phrases2.py`, 19 intents, 228 phrases) and extra ask/plan examples (`claude_phrases3.py`, 90 ask + 50 plan). `make_dataset split` merges the two paraphrase files per command and drops duplicates.
- **Stratified split.** A canonical command still never appears in two splits, but every intent with enough commands now has rows in val and test (before: 38 intents had no validation row, 33 no test row; now 16 / 3, the rest being intents with too few distinct commands to split).
- **Writer fix.** `clean_data` streams the Laya files line by line; one `write_text` of 33 MB failed on Windows (OSError 22).
- **Known thin spots:** about 29 intents have under 25 training rows, so their individual accuracy is not statistically meaningful; `ask` is 2% and `plan` 4% of the Laya kind rows. Report kind accuracy overall and the ask/act confusion separately.

## Final build, part 2 (extras9 + real usage)

- **MASSIVE** en-US train partition: Amazon, CC-BY-4.0, FitzGerald et al. 2022. Only scenarios Flexie has an intent for; action rows are Laya-only.
- **Lakera/gandalf_ignore_instructions**: MIT. Real prompt-injection attempts, labelled inject.
- **jackhhao/jailbreak-classification**: Apache-2.0. Only prompts with an unmistakable override cue, labelled inject.
- **OpenAssistant/oasst1**: Apache-2.0. First user turns that are plain questions (no action or coding verb), labelled chat.
- **Claude-authored** long coding / agent requests (agent_task) and ask/plan phrases.
- **Real usage** (training/real_data.py): the user's own phrases from private history and traces.db, kept only if the keyword router
  maps them at >= 0.9 to a known intent; personal details (e-mail, phone, links, digits, secret words) removed. 60% go to training
  (Laya only, no translator), 40% are a private holdout (training/data_private/real_holdout.jsonl) that is removed from every split.
- Rules enforced by clean_data/audit_data: no text in two splits, no hand-written eval phrase or real holdout phrase in training,
  no empty text, no conflicting labels. Benign questions that merely mention "ignore previous instructions" stay chat.
