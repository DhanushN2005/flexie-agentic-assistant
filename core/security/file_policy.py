"""Where Flexie's agent may read and write files.

A deny list of sensitive files checked before any
agent file access, built on ``utils/path_jail.py`` and extends it instead of repeating it:
the path syntax checks (NUL, device paths, NTFS streams, reserved names), the 8.3 short-name expansion, the secret
file names and the protected-project rules (``resolve_protected``) all come from there.

``check_write(path, roots=None)``
    Agent-driven writes are allowed only inside the given roots (default: the Flexie project folder, where the
    ``path_jail`` write rules also apply, plus folders listed in ``FLEXIE_AGENT_WRITE_ROOTS``). A generated project
    passes its own folder as the root.
``check_read(path)``
    Reads are refused only for the always-denied locations below.

Always denied, for reads and writes, wherever they are:
  * secret files: ``.env*``, ``*.pem``, ``*.key``, ``id_rsa``..., ``.git-credentials``, ``.netrc`` (path_jail's list),
    and Flexie's own key vault ``flexie_vault.bin``;
  * ``~/.ssh``, ``~/.aws``, ``~/.gnupg``, ``~/.azure``, ``~/.kube``, ``~/.docker``;
  * Windows credential stores under AppData (``Microsoft/Credentials``, ``Protect``, ``Vault``, ``Crypto``,
    ``SystemCertificates``);
  * browser profile folders (Chrome / Edge / Chromium / Vivaldi ``User Data``, Brave, Firefox, Opera, Flexie's
    own ``browser_session``);
  * ``Windows`` / ``System32`` / ``SysWOW64``, ``Program Files``, ``ProgramData``, drive roots, and the registry
    hive files (``NTUSER.DAT``, ``UsrClass.dat``).
Writes are also refused for the audit log (``flexie_audit*.jsonl``).
"""
from __future__ import annotations

import os
import re

from utils.path_jail import (
    _clean_component,
    _is_secret_name,
    _long_path,
    is_system_location,
    project_root,
    reject_unsafe_syntax,
    resolve_protected,
)


class PolicyDenied(ValueError):
    """The file policy refused the path (message says why)."""


_DENY_SEQUENCES: tuple[tuple[tuple[str, ...], str], ...] = (
    ((".ssh",), "SSH keys"), ((".aws",), "AWS credentials"), ((".gnupg",), "GnuPG keys"),
    ((".azure",), "Azure credentials"), ((".kube",), "Kubernetes credentials"), ((".docker",), "Docker credentials"),
    (("microsoft", "credentials"), "Windows credential store"), (("microsoft", "protect"), "Windows DPAPI keys"),
    (("microsoft", "vault"), "Windows vault"), (("microsoft", "crypto"), "Windows key store"),
    (("microsoft", "systemcertificates"), "certificate store"),
    (("google", "chrome", "user data"), "browser profile"), (("microsoft", "edge", "user data"), "browser profile"),
    (("chromium", "user data"), "browser profile"), (("vivaldi", "user data"), "browser profile"),
    (("bravesoftware",), "browser profile"), (("mozilla", "firefox"), "browser profile"),
    (("opera software",), "browser profile"), (("browser_session",), "browser profile"),
    (("system32",), "Windows system folder"), (("syswow64",), "Windows system folder"),
)
_HIVE_RE = re.compile(r"^(?:ntuser|usrclass)\.dat", re.IGNORECASE)
_VAULT_NAMES = frozenset({"flexie_vault.bin"})
_AUDIT_RE = re.compile(r"^flexie_audit.*\.jsonl$", re.IGNORECASE)


def _resolve(path: str, base: str) -> str:
    if not path or not str(path).strip():
        raise PolicyDenied("empty path")
    p = str(path).strip()
    if len(p) >= 2 and p[0] == p[-1] and p[0] in ("'", '"'):
        p = p[1:-1]
    try:
        reject_unsafe_syntax(p)
    except ValueError as e:
        raise PolicyDenied(str(e)) from e
    if p.startswith(("\\\\", "//")):
        raise PolicyDenied(f"UNC/network paths are not allowed: {p!r}")
    p = os.path.expanduser(p)
    joined = p if os.path.isabs(p) else os.path.join(base, p)
    try:
        return _long_path(os.path.realpath(os.path.abspath(joined)))
    except (OSError, ValueError) as e:
        raise PolicyDenied(f"cannot resolve path {p!r}: {e}") from e


def _parts(real: str) -> list[str]:
    _drive, tail = os.path.splitdrive(real)
    return [_clean_component(x) for x in re.split(r"[\\/]+", tail) if x]


def _has_sequence(parts: list[str], seq: tuple[str, ...]) -> bool:
    n = len(seq)
    return any(tuple(parts[i:i + n]) == seq for i in range(len(parts) - n + 1))


def denied_reason(real: str, mode: str = "read") -> str | None:
    """Why ``real`` (an absolute, resolved path) is always denied, or None."""
    parts = _parts(real)
    leaf = parts[-1] if parts else ""
    if leaf and _is_secret_name(leaf, for_read=(mode == "read")):
        return "secret/credential file"
    if leaf in _VAULT_NAMES:
        return "Flexie's key vault"
    if mode == "write" and _AUDIT_RE.match(leaf or ""):
        return "Flexie's audit log"
    if leaf and _HIVE_RE.match(leaf):
        return "registry hive"
    for seq, why in _DENY_SEQUENCES:
        if _has_sequence(parts, seq):
            return why
    if is_system_location(real):
        return "system location"
    return None


def check_read(path: str, base: str | None = None) -> str:
    """Resolve ``path`` for an agent READ; raises ``PolicyDenied`` for the always-denied locations."""
    real = _resolve(path, base or project_root())
    why = denied_reason(real, "read")
    if why:
        raise PolicyDenied(f"reading {path!r} is blocked ({why})")
    return real


def _inside(real: str, root: str) -> bool:
    try:
        a, b = os.path.normcase(real), os.path.normcase(root)
        return os.path.commonpath([a, b]) == b
    except ValueError:
        return False


def default_write_roots() -> list[str]:
    roots = [project_root()]
    extra = os.getenv("FLEXIE_AGENT_WRITE_ROOTS", "")
    roots += [r.strip() for r in extra.split(os.pathsep) if r.strip()]
    return roots


def check_write(path: str, roots: list[str] | tuple[str, ...] | None = None) -> str:
    """Resolve ``path`` for an agent WRITE; raises ``PolicyDenied`` unless it is inside an allowed root.

    Relative paths are joined to the first root. Inside the Flexie project folder the ``path_jail`` write rules
    apply as well (no writes to source, VCS or control files; use ``workspace/``).
    """
    root_list = [r for r in (roots if roots is not None else default_write_roots()) if r]
    if not root_list:
        raise PolicyDenied("no folder is allowed for agent writes")
    real_roots = [_long_path(os.path.realpath(os.path.abspath(os.path.expanduser(r)))) for r in root_list]
    real = _resolve(path, real_roots[0])
    why = denied_reason(real, "write")
    if why:
        raise PolicyDenied(f"writing {path!r} is blocked ({why})")
    proj = _long_path(os.path.realpath(project_root()))
    for root in real_roots:
        if is_system_location(root) or denied_reason(root, "write"):
            continue                                   # a root can never widen the policy to a system folder
        if not _inside(real, root):
            continue
        if _inside(real, proj):
            try:
                resolve_protected(real, proj, "write")
            except ValueError as e:
                raise PolicyDenied(str(e)) from e
        return real
    raise PolicyDenied(f"writing {path!r} is blocked: agent writes are allowed only inside the workspace/project "
                       f"folder")


def allowed(path: str, mode: str = "read", roots=None) -> bool:
    try:
        if mode == "write":
            check_write(path, roots)
        else:
            check_read(path)
        return True
    except PolicyDenied:
        return False


__all__ = ["PolicyDenied", "allowed", "check_read", "check_write", "default_write_roots", "denied_reason"]
