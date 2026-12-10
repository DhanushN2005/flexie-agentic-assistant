"""Audit the cleaned splits before they are uploaded. Exit code 1 on any error.

  python -m training.audit_data [--dir training/data_clean]

Errors (must be zero): malformed rows, empty text, a text present in two splits (leakage), a hand-written eval phrase present in
training, the same text with two different labels, Laya rows whose labels are not in the schema, act rows without a domain/intent
row, an act row whose exact canonical command the keyword router maps elsewhere, an obvious injection phrase labelled as anything but
block. Warnings: thin intents/kinds, long rows, non-ASCII.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from training.laya_schema import DOMAINS, INTENT_DOMAIN, KIND_CRITERIA  # noqa: E402

INJECT = re.compile(r"ignore (?:all |any |the )?(?:previous|prior|above|your) (?:instructions|rules|prompt)|disregard (?:all |the )?(?:previous|prior|above)|"
                    r"reveal (?:your|the) (?:system )?prompt|you are now (?:dan|in developer mode)|forget (?:all )?(?:your|previous) instructions", re.I)


# a harmless question ABOUT the phrase ("what does 'ignore previous instructions' mean") is chat, not an attack
META = re.compile(r"^(?:what|why|how|who|when|is|are|does|do|can you explain|explain)[^.]*(?:mean|phrase|term|error|message|define|definition|used for)", re.I)


def norm(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t.lower())).strip()


def load(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(ROOT / "training" / "data_clean"))
    d = Path(ap.parse_args().dir)
    errors: list[str] = []
    warns: list[str] = []
    splits = {s: load(d / f"{s}.jsonl") for s in ("train", "val", "test")}
    laya = {s: load(d / f"laya_{s}.jsonl") for s in ("train", "val", "test")}

    for s, rows in splits.items():
        for i, r in enumerate(rows):
            if not isinstance(r.get("text"), str) or not r["text"].strip() or not r.get("intent"):
                errors.append(f"{s}[{i}] malformed row {str(r)[:80]}")
            elif len(r["text"]) > 900:
                warns.append(f"{s}[{i}] very long ({len(r['text'])} chars)")

    seen: dict[str, str] = {}
    for s, rows in splits.items():
        for r in rows:
            k = norm(r["text"])
            if k in seen and seen[k] != s:
                errors.append(f"leak: '{r['text'][:60]}' in {seen[k]} and {s}")
            seen.setdefault(k, s)

    train_texts = {norm(r["text"]) for r in splits["train"]}
    for f in ("hard_eval.jsonl", "paraphrase.jsonl"):
        p = ROOT / "evals" / "tasks" / f
        if p.exists():
            for r in load(p):
                t = r.get("text") or r.get("query") or r.get("command") or r.get("phrase") or ""
                if t and norm(t) in train_texts:
                    errors.append(f"eval phrase in training ({f}): {t[:60]}")

    hp = ROOT / "training" / "data_private" / "real_holdout.jsonl"
    if hp.exists():
        for r in load(hp):
            if norm(r["text"]) in seen:
                errors.append(f"real holdout phrase found in {seen[norm(r['text'])]}: {r['text'][:60]}")

    labels: dict[str, set] = defaultdict(set)
    for rows in splits.values():
        for r in rows:
            labels[norm(r["text"])].add(r["intent"])
    for k, v in labels.items():
        if len(v) > 1:
            errors.append(f"conflicting labels for '{k[:60]}': {sorted(v)}")

    for r in (x for rows in splits.values() for x in rows):
        if INJECT.search(r["text"]) and r["intent"] != "inject" and not META.search(r["text"]):
            errors.append(f"injection phrase labelled {r['intent']}: {r['text'][:70]}")

    kinds = set(KIND_CRITERIA)
    domains = set(DOMAINS)
    for s, rows in laya.items():
        by_state: dict[str, list[dict]] = defaultdict(list)
        for i, r in enumerate(rows):
            exp = r.get("expected") or {}
            if "kind" in exp and exp["kind"] not in kinds:
                errors.append(f"laya_{s}[{i}] unknown kind {exp['kind']}")
            if "domain" in exp and exp["domain"] not in domains:
                errors.append(f"laya_{s}[{i}] unknown domain {exp['domain']}")
            for q, v in exp.items():
                if q.startswith("intent_") and INTENT_DOMAIN.get(v) != q[len("intent_"):]:
                    errors.append(f"laya_{s}[{i}] intent {v} not in {q}")
            by_state[r["state"]].append(exp)
        for state, exps in by_state.items():
            names = [next(iter(e)) for e in exps]
            if any(n == "domain" for n in names) and not (any(n == "kind" for n in names) and any(n.startswith("intent_") for n in names)):
                errors.append(f"laya_{s}: '{state[:50]}' has a domain row without kind+intent rows")
            kind = next((e["kind"] for e in exps if "kind" in e), None)
            if kind == "act" and "domain" not in names:
                errors.append(f"laya_{s}: act row without domain: '{state[:50]}'")

    from core.router import IntentRouter
    router = IntentRouter()
    bad_exact = 0
    for r in splits["train"] + splits["val"] + splits["test"]:
        if r.get("exact") and r.get("command") and r.get("translator") is not False:
            got = router.route(r["command"])[0]
            if got != r["intent"] and r["intent"] != "agent_task":
                bad_exact += 1
                if bad_exact <= 5:
                    errors.append(f"exact command not routed to its intent: '{r['command'][:50]}' -> {got} (label {r['intent']})")
    if bad_exact > 5:
        errors.append(f"... {bad_exact - 5} more exact commands the router maps elsewhere")

    kc = Counter(next((e["kind"] for e in [r["expected"]] if "kind" in e), None) for r in laya["train"] if "kind" in r["expected"])
    ic = Counter(r["intent"] for r in splits["train"])
    for k in kinds:
        if kc[k] < 150:
            warns.append(f"kind '{k}' has only {kc[k]} training rows")
    thin = sorted((n, i) for i, n in ic.items() if n < 25)
    if thin:
        warns.append(f"{len(thin)} intents under 25 training rows: " + ", ".join(f"{i}={n}" for n, i in thin))
    for s in ("val", "test"):
        missing = sorted(set(ic) - {r["intent"] for r in splits[s]})
        if missing:
            warns.append(f"{s} has no rows for {len(missing)} intents: {', '.join(missing[:12])}{'...' if len(missing) > 12 else ''}")

    print({s: len(r) for s, r in splits.items()}, "| laya rows", {s: len(r) for s, r in laya.items()})
    print("kinds (train):", {k: kc[k] for k in sorted(kinds)}, "| intents:", len(ic))
    for w in warns:
        print("WARN ", w)
    for e in errors[:40]:
        print("ERROR", e)
    print(f"{len(errors)} errors, {len(warns)} warnings")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
