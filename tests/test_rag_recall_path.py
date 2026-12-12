"""Per-turn memory recall path: structured memory is independent of the vector store,
vector recall is bounded by a deadline, and injected memory has no duplicate lines."""
import time
from types import SimpleNamespace

from core.brain import Brain
from core.memory_manager import MemoryCategory
from utils.config import Config


class _Stop(Exception):
    pass


def _brain(vector_store, hits):
    seen = {}

    class Comp:
        def compile(self, sp, ctx):
            seen.update(ctx)
            raise _Stop()

    b = Brain.__new__(Brain)
    b._ask_local_engine = lambda *a, **k: None    # never wait on whatever local Ollama this machine has (or lacks)
    b.context_compiler = Comp()
    b.vector_store = vector_store
    b.memory_manager = SimpleNamespace(search=lambda *a, **k: hits)
    b.system_prompt = "sys"
    return b, seen


def _run(b):
    try:
        b._ask_impl("what is my favorite color", None, None, False, True)
    except Exception:
        pass  # brain swallows the compile stop; later provider calls are irrelevant


FACT = SimpleNamespace(key="favorite color", value="blue", category=MemoryCategory.FACTS)


def test_structured_memory_is_injected_when_vector_store_is_down():
    vs = SimpleNamespace(rag_available=False, search_episodes=lambda q, limit=5: 1 / 0)
    b, seen = _brain(vs, [FACT])
    _run(b)
    assert seen.get("memory_entries") == [FACT]
    assert seen.get("memory") == ""


def test_structured_memory_is_injected_when_there_is_no_vector_store():
    b, seen = _brain(None, [FACT])
    _run(b)
    assert seen.get("memory_entries") == [FACT]


def test_slow_vector_recall_cannot_stall_the_turn(monkeypatch):
    monkeypatch.setattr(Config, "RAG_VECTOR_BUDGET", 0.15, raising=False)

    def slow(q, limit=5):
        time.sleep(2.0)
        return [{"id": "x", "text": "late episode", "metadata": {}}]

    b, seen = _brain(SimpleNamespace(rag_available=True, search_episodes=slow), [FACT])
    t0 = time.perf_counter()
    _run(b)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0, f"turn waited {elapsed:.2f}s for a stalled vector store"
    assert seen.get("memory_entries") == [FACT]   # structured memory still used
    assert seen.get("memory") == ""               # the late episode is dropped for this turn


def test_fast_vector_recall_is_used_and_carries_text_only(monkeypatch):
    monkeypatch.setattr(Config, "RAG_VECTOR_BUDGET", 1.0, raising=False)
    ep = {"id": "fact_123_abcdef_4-1a2b3c4d", "text": "User likes jazz", "metadata": {"ts": 1.0}}
    b, seen = _brain(SimpleNamespace(rag_available=True, search_episodes=lambda q, limit=5: [ep]), [FACT])
    _run(b)
    assert seen["memory"] == "User likes jazz"      # no id / metadata noise in the prompt
    assert seen.get("memory_entries") == [FACT]


def test_vector_failure_degrades_to_structured_memory():
    def boom(q, limit=5):
        raise RuntimeError("ollama down")

    b, seen = _brain(SimpleNamespace(rag_available=True, search_episodes=boom), [FACT])
    _run(b)
    assert seen.get("memory_entries") == [FACT]
    assert seen.get("memory") == ""


def test_compiler_dedupes_repeated_and_restated_lines():
    from context.compiler import ContextCompiler
    entry = SimpleNamespace(key="favorite color", value="my favorite color is blue",
                            category=MemoryCategory.FACTS)
    dup = SimpleNamespace(key="note", value="Dentist at 5pm", category=MemoryCategory.FACTS)
    out = ContextCompiler().compile(
        "SYS", {"memory": "My favorite color is blue\ndentist at 5pm", "memory_entries": [entry, dup]})
    body = out[out.index(ContextCompiler.MEMORY_OPEN):out.index(ContextCompiler.MEMORY_CLOSE)]
    assert body.lower().count("my favorite color is blue") == 1
    assert body.lower().count("dentist at 5pm") == 1


def test_compiler_keeps_distinct_lines_in_order():
    from context.compiler import ContextCompiler
    out = ContextCompiler().compile("SYS", {"memory": "alpha\nbeta\nalpha\ngamma"})
    body = out[out.index(ContextCompiler.MEMORY_OPEN) + len(ContextCompiler.MEMORY_OPEN):
               out.index(ContextCompiler.MEMORY_CLOSE)].split()
    assert body == ["alpha", "beta", "gamma"]
