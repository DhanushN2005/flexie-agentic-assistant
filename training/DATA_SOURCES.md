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
