"""Shared fakes for the learning tests."""
import types

from core.learning import Learning
from core.learning.store import LearningStore


class FakePerms:
    def __init__(self):
        self.is_tainted = False


def make_orch(tmp_path, mode="on", tainted=False, monkeypatch=None):
    from core.learning import policy
    policy.set_mode(mode)
    said = []
    perms = FakePerms()
    perms.is_tainted = tainted
    o = types.SimpleNamespace(speak=lambda t, **k: said.append(t), permission_system=perms, _agent_tainted=False,
                              _any_pending_question=lambda: False, _controller_pending=lambda: False, said=said, handled=[])

    def handle(cmd, **kw):
        o.handled.append(cmd)
        return True
    o.handle_command = handle
    o.learning = Learning(o, LearningStore(str(tmp_path / "learning.db")))
    return o
