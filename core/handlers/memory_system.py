import os
import re


_RECALL_Q = re.compile(
    r"\b(?:what|which|list|show|tell\s+me|read\s+(?:me\s+)?(?:out\s+)?)\b.*\b(?:i\s+(?:have\s+)?(?:asked|told|wanted|"
    r"said)|did\s+i\s+(?:ask|tell))\b.*\b(?:remember|memori[sz]e|keep\s+in\s+mind|save|note)\b"
    r"|\bwhat\s+(?:all\s+)?(?:do|did|have)\s+you\s+(?:remember(?:ed)?|know|stored|saved|memori[sz]ed)\b"
    r"|\b(?:memory\s+search|search\s+(?:your|my)\s+memor(?:y|ies))\b"
    r"|\b(?:list|show|tell\s+me|read)\s+(?:me\s+)?(?:all\s+)?(?:my|your|the)\s+(?:saved\s+)?memor(?:y|ies)\b",
    re.I)


def _recall_all(orch, full: bool = False) -> str:
    """Every stored fact/preference, deduplicated. ``full`` lifts the short spoken cap."""
    facts: list[str] = []
    mm = getattr(orch, "memory_manager", None)
    if mm:
        try:
            from core.memory_manager import MemoryCategory
            for e in mm.get_by_category(MemoryCategory.PREFERENCES) + mm.get_by_category(MemoryCategory.FACTS):
                facts.append(f"{e.key}: {e.value}")
        except Exception:  # noqa: BLE001
            pass
    if not facts and getattr(orch, "awareness", None):
        try:
            facts = list(orch.awareness.recall_facts(limit=50))
        except Exception:  # noqa: BLE001
            pass
    if not facts and getattr(orch, "memory", None) is not None and hasattr(orch.memory, "all_facts"):
        try:
            facts = [f"{k}: {v}" for k, v, _ in orch.memory.all_facts()]
        except Exception:  # noqa: BLE001
            pass
    seen, uniq = set(), []
    for f in facts:
        k = re.sub(r"\s+", " ", str(f).lower()).strip()
        if k and k not in seen:
            seen.add(k)
            uniq.append(str(f))
    if not uniq:
        return "You haven't asked me to remember anything yet. Say 'remember that ...' and I'll keep it."
    shown = uniq if full else uniq[:10]
    more = "" if len(shown) == len(uniq) else f"\n…and {len(uniq) - len(shown)} more. Say 'tell me everything you remember'."
    return (f"You've asked me to remember {len(uniq)} thing{'s' if len(uniq) != 1 else ''}:\n"
            + "\n".join(f"• {f}" for f in shown) + more)


def handle_memory_system(orch, c):
    """Unified natural-language memory interface."""
    orch.send_to_ui("STATE", "PROCESSING")
    cmd = c.lower().strip()
    cmd = re.sub(r"^(flexi|flexie|hey flexie|ok flexie)\b", "", cmd).strip()

    mm = getattr(orch, "memory_manager", None)

    # 1. Forget / delete commands
    if any(cmd.startswith(p) for p in ["forget that ", "forget ", "remove memory ", "delete memory "]):
        target = re.sub(r"^(forget that|forget|remove memory|delete memory)\s*", "", cmd).strip()
        if not target:
            response = "What would you like me to forget?"
        else:
            from core.memory_facade import MemoryFacade
            report = MemoryFacade(orch).forget(target)
            if report.total:
                response = f"I have forgotten: {target}."
            elif report.errors:
                response = f"I couldn't fully forget '{target}' — some memory stores failed."
            else:
                response = f"I couldn't find any memory matching '{target}'."

    # 2a. Questions about memory ("what did I ask you to remember") are recall, not a new fact to store.
    elif _RECALL_Q.search(cmd):
        response = _recall_all(orch, full=bool(re.search(r"\b(?:fully|full|all|everything|every|complete)\b", cmd)))

    # 2. Explicit Remember / Take Note commands
    elif any(w in cmd for w in [
        "remember that", "remember this", "keep in mind", "don't forget", "remember",
        "take a note", "make a note", "write this down", "note this", "jot down",
        "note to self", "save note", "create note", "add note", "save this idea",
    ]):
        raw_cmd = re.sub(r"^(flexi|flexie|hey flexie|ok flexie)\b", "", c, flags=re.IGNORECASE).strip()
        fact = re.sub(
            r"^(?:remember that|remember this|keep in mind|don't forget|remember|"
            r"take a note(?:\s+that|\s+to)?|make a note(?:\s+that|\s+to)?|write this down|"
            r"note this|jot down|note to self|save note|create note|add note|save this idea)\s*[:,-]?\s*",
            "", raw_cmd, flags=re.IGNORECASE,
        ).strip()
        if fact:
            # Determine category: preferences vs facts
            is_pref = any(p in fact.lower() for p in ["i like", "i prefer", "my favorite", "my preferred", "i love"])

            # Key/value extraction if phrased as "X is Y" or "X are Y"
            fact_lower = fact.lower()
            if " is " in fact_lower or " are " in fact_lower:
                sep = " is " if " is " in fact_lower else " are "
                idx = fact_lower.index(sep)
                store_key = fact[:idx].strip()
                store_val = fact[idx + len(sep):].strip()
            else:
                store_key = fact[:50].strip()
                store_val = fact.strip()

            from core.memory_facade import MemoryFacade
            from core.memory_manager import MemoryCategory
            cat = MemoryCategory.PREFERENCES if is_pref else MemoryCategory.FACTS
            MemoryFacade(orch).remember_fact(store_key, store_val, raw_fact=fact, category=cat)

            response = f"Got it. I'll remember that: {fact}"
        else:
            response = "What would you like me to remember?"

    # 3. View / Open memory wiki
    elif any(w in cmd for w in ["show memory", "open memory", "memory wiki", "view memory"]):
        if mm:
            wiki_content = mm.export_to_markdown()
            data_dir = os.path.join(os.path.dirname(__file__), "..", "..", "data")
            wiki_path = os.path.abspath(os.path.join(data_dir, "MEMORY.md"))
            orch.send_to_ui("SAY", f"### 🧠 Memory Wiki\n\n```markdown\n{wiki_content}\n```")
            response = f"Your memory wiki is saved at {wiki_path} and displayed on your screen."
        else:
            response = "Memory wiki is not currently available."

    # 4. Recall / what do you remember / list memory
    elif any(w in cmd for w in [
        "what do you remember", "what have you learned", "what do you know",
        "list memory", "recall", "what did we discuss", "what did i save", "what did i write",
    ]):
        facts = []
        if mm:
            from core.memory_manager import MemoryCategory
            prefs = mm.get_by_category(MemoryCategory.PREFERENCES)
            learned = mm.get_by_category(MemoryCategory.FACTS)
            all_entries = prefs + learned
            if all_entries:
                facts = [f"{e.key}: {e.value}" for e in all_entries[:7]]

        if not facts and hasattr(orch, "awareness") and orch.awareness:
            facts = orch.awareness.recall_facts(limit=5)

        if not facts and hasattr(orch, "memory") and hasattr(orch.memory, "all_facts"):
            raw_facts = orch.memory.all_facts()
            facts = [f"{k}: {v}" for k, v, _ in raw_facts[:5]]

        response = "Here is what I remember about you:\n" + "\n".join(f"• {f}" for f in facts) if facts else "My memory is currently empty. Tell me something to remember!"

    elif any(w in cmd for w in ["memory stats", "memory status", "how much do you remember"]):
        if mm:
            response = mm.to_summary()
        elif hasattr(orch, "memory_system") and orch.memory_system:
            response = orch.memory_system.get_memory_stats()
        else:
            response = "Memory system active."

    elif any(w in cmd for w in ["recent conversations", "what did we talk about", "conversation history"]):
        if hasattr(orch, "memory_system") and orch.memory_system:
            response = orch.memory_system.get_context_summary()
        else:
            response = "No recent conversation history available."

    elif any(w in cmd for w in ["search memory", "search for", "search notes", "find my notes", "recall note"]):
        query = re.search(r"(?:search memory|search for|search notes|find my notes|recall note)\s+(.+)", cmd)
        if query:
            q_text = query.group(1).strip()
            results = []
            if mm:
                entries = mm.search(q_text, limit=5)
                results = [f"• {e.key}: {e.value}" for e in entries]
            elif hasattr(orch, "memory_system") and orch.memory_system:
                results = orch.memory_system.search_memory(q_text)
            response = "\n".join(results) if results else f"No memories found matching '{q_text}'."
        else:
            response = "What should I search for in my memory?"

    elif any(w in cmd for w in ["popular topics", "what topics", "most discussed"]):
        if hasattr(orch, "memory_system") and orch.memory_system:
            topics = orch.memory_system.get_popular_topics(5)
            if topics:
                response = "Most discussed topics: " + ", ".join(f"{t['topic']} ({t['frequency']} times)" for t in topics)
            else:
                response = "No topics tracked yet."
        else:
            response = "No topics tracked yet."
    else:
        if mm:
            response = mm.to_summary()
        elif hasattr(orch, "memory_system") and orch.memory_system:
            response = orch.memory_system.get_context_summary()
        else:
            response = "Memory system is online."

    orch.ctx.update(last_response=response, query=c)
    orch.speak(response)
    return True
