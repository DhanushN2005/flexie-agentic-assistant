"""Encrypted key vault: API keys stored with Windows DPAPI instead of plain text in ``.env``.

Set / list / delete commands, values read with a hidden
prompt, names listed without values. Encrypted with Windows DPAPI
(``CryptProtectData``), so the values can only be decrypted by the same Windows user on the same machine and there
is no key file to leak.

File: ``data_file('flexie_vault.bin')`` (or ``FLEXIE_VAULT_PATH``): JSON with one DPAPI blob per name. Names are
visible, values are not.

CLI::

    python -m core.security.vault set GROQ_API_KEY     # value asked with getpass, never echoed
    python -m core.security.vault list                 # names only
    python -m core.security.vault delete GROQ_API_KEY
    python -m core.security.vault migrate              # move keys from .env into the vault (asks first)

``utils/config.py`` reads a key from the vault only when it is not already in the environment (the environment
and ``.env`` still win), so nothing changes for anyone who does not use the vault.

Windows only: on other systems every command refuses with a clear message and reads return nothing.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sys
import tempfile
import threading
from datetime import datetime

from utils.paths import data_file

VAULT_NAME = "flexie_vault.bin"
_ENTROPY = b"Flexie key vault v1"
_FORMAT = "flexie-vault"
_CRYPTPROTECT_UI_FORBIDDEN = 0x1
_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,99}$")
_SECRET_NAME_RE = re.compile(r"(_API_KEY$|_KEY$|_TOKEN$|SECRET|PASSWORD|PASSWD|^FLEXIE_PASS$)", re.IGNORECASE)
NOT_SUPPORTED = ("The Flexie key vault uses Windows DPAPI and works only on Windows. "
                 "On this system keep your keys in the environment or in .env.")
_lock = threading.RLock()


class VaultError(RuntimeError):
    pass


def supported() -> bool:
    return sys.platform == "win32"


def vault_path() -> str:
    return os.getenv("FLEXIE_VAULT_PATH") or data_file(VAULT_NAME)


def valid_name(name: str) -> bool:
    return bool(_NAME_RE.match(name or ""))


# ------------------------------------------------------------------------------------------------ DPAPI
def _protect(data: bytes) -> bytes:
    if not supported():
        raise VaultError(NOT_SUPPORTED)
    try:
        import win32crypt  # type: ignore[import-not-found]
        return bytes(win32crypt.CryptProtectData(data, "Flexie", _ENTROPY, None, None, _CRYPTPROTECT_UI_FORBIDDEN))
    except ImportError:
        return _ctypes_dpapi(data, protect=True)


def _unprotect(blob: bytes) -> bytes:
    if not supported():
        raise VaultError(NOT_SUPPORTED)
    try:
        import win32crypt  # type: ignore[import-not-found]
        return bytes(win32crypt.CryptUnprotectData(blob, _ENTROPY, None, None, _CRYPTPROTECT_UI_FORBIDDEN)[1])
    except ImportError:
        return _ctypes_dpapi(blob, protect=False)


def _ctypes_dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob_of(b: bytes):
        buf = ctypes.create_string_buffer(b, len(b))
        return BLOB(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    src, _keep1 = blob_of(data)
    ent, _keep2 = blob_of(_ENTROPY)
    out = BLOB()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(src), "Flexie", ctypes.byref(ent), None, None,
                                      _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(src), None, ctypes.byref(ent), None, None,
                                        _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
    if not ok:
        raise VaultError(f"DPAPI {'encryption' if protect else 'decryption'} failed "
                         f"(error {ctypes.get_last_error()})")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


# ------------------------------------------------------------------------------------------------ the vault
class Vault:
    def __init__(self, path: str | None = None):
        self._path = path

    @property
    def path(self) -> str:
        return self._path or vault_path()

    def _load(self) -> dict:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return {}
        except (OSError, ValueError) as e:
            raise VaultError(f"the vault file is unreadable: {e}") from e
        if not isinstance(data, dict) or data.get("format") != _FORMAT or not isinstance(data.get("entries"), dict):
            raise VaultError("the vault file is not a Flexie vault")
        return data["entries"]

    def _save(self, entries: dict) -> None:
        path = self.path
        folder = os.path.dirname(os.path.abspath(path)) or "."
        os.makedirs(folder, exist_ok=True)
        payload = json.dumps({"format": _FORMAT, "version": 1, "entries": entries}, indent=1, sort_keys=True)
        fd, tmp = tempfile.mkstemp(prefix=".flexie_vault_", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, path)
        except Exception:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise

    def names(self) -> list[str]:
        return sorted(self._load())

    def get(self, name: str) -> str | None:
        entry = self._load().get(name)
        if not entry:
            return None
        blob = base64.b64decode(entry["blob"])
        return _unprotect(blob).decode("utf-8")

    def set(self, name: str, value: str) -> None:
        if not supported():
            raise VaultError(NOT_SUPPORTED)
        if not valid_name(name):
            raise VaultError(f"invalid key name {name!r} (letters, digits and _ only)")
        if not value:
            raise VaultError("refusing to store an empty value")
        with _lock:
            entries = self._load()
            blob = _protect(value.encode("utf-8"))
            entries[name] = {"blob": base64.b64encode(blob).decode("ascii"),
                             "updated": datetime.now().astimezone().isoformat(timespec="seconds")}
            self._save(entries)

    def delete(self, name: str) -> bool:
        with _lock:
            entries = self._load()
            if name not in entries:
                return False
            entries.pop(name)
            self._save(entries)
            return True


def get_secret(name: str, path: str | None = None) -> str | None:
    """The vault value for ``name``, or None (no vault, not Windows, not stored, unreadable). Never raises."""
    if not supported():
        return None
    try:
        p = path or vault_path()
        if not os.path.exists(p):
            return None
        return Vault(p).get(name)
    except Exception:  # noqa: BLE001
        return None


def load_into_environ(environ=None, path: str | None = None) -> list[str]:
    """Copy vault keys into ``environ`` (default ``os.environ``) for names that are unset or empty there.

    The environment always wins. Returns the names that were filled in. Never raises.
    """
    env = os.environ if environ is None else environ
    if not supported():
        return []
    p = path or vault_path()
    if not os.path.exists(p):
        return []
    loaded = []
    try:
        v = Vault(p)
        for name in v.names():
            if env.get(name):
                continue
            try:
                value = v.get(name)
            except Exception:  # noqa: BLE001
                continue
            if value:
                env[name] = value
                loaded.append(name)
    except Exception:  # noqa: BLE001
        return loaded
    return loaded


# ------------------------------------------------------------------------------------------------ .env migration
_ENV_LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def _unquote(v: str) -> str:
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
        return v[1:-1]
    if " #" in v:
        v = v.split(" #", 1)[0].rstrip()
    return v


def env_secrets(text: str) -> dict[str, str]:
    """{name: value} of the secret-looking, non-empty assignments in .env text."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = _ENV_LINE.match(line)
        if not m:
            continue
        name, value = m.group(1), _unquote(m.group(2))
        if value and _SECRET_NAME_RE.search(name):
            out[name] = value
    return out


def env_without(text: str, names) -> str:
    """``.env`` text with the assignments of ``names`` replaced by a comment that holds no value."""
    names = set(names)
    lines = []
    for line in text.splitlines(keepends=True):
        m = _ENV_LINE.match(line.rstrip("\r\n")) if not line.lstrip().startswith("#") else None
        if m and m.group(1) in names:
            eol = "\r\n" if line.endswith("\r\n") else "\n" if line.endswith("\n") else ""
            lines.append(f"# {m.group(1)} is kept in the encrypted vault (python -m core.security.vault list){eol}")
        else:
            lines.append(line)
    return "".join(lines)


def _free_backup_name(env_path: str) -> str:
    target = env_path + ".bak"
    n = 1
    while os.path.exists(target):
        target = f"{env_path}.bak.{n}"
        n += 1
    return target


def migrate(env_path: str, vault: Vault | None = None, confirm=input, out=print) -> int:
    """Move secret keys from ``env_path`` into the vault after confirmation. Returns how many moved."""
    if not supported():
        raise VaultError(NOT_SUPPORTED)
    try:
        with open(env_path, encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError:
        out(f"No .env file at {env_path}; nothing to migrate.")
        return 0
    found = env_secrets(text)
    if not found:
        out("No API keys or secrets found in .env.")
        return 0
    out("These keys will be moved into the encrypted vault and removed from .env:")
    for name in sorted(found):
        out(f"  {name}")
    answer = (confirm(f"Move {len(found)} key(s)? A copy of the current .env is kept as .env.bak [y/N] ") or "")
    if answer.strip().lower() not in ("y", "yes"):
        out("Nothing changed.")
        return 0
    v = vault or Vault()
    for name, value in found.items():
        v.set(name, value)
        if v.get(name) != value:
            raise VaultError(f"{name} did not read back correctly; .env was not changed")
    backup = _free_backup_name(env_path)
    shutil.copy2(env_path, backup)
    folder = os.path.dirname(os.path.abspath(env_path)) or "."
    fd, tmp = tempfile.mkstemp(prefix=".env_", dir=folder)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(env_without(text, found))
    os.replace(tmp, env_path)
    out(f"Moved {len(found)} key(s). The old .env is at {backup}: it still holds the plain-text keys, so delete it "
        "once Flexie works.")
    return len(found)


# ------------------------------------------------------------------------------------------------ CLI
def _audit(action: str, name: str) -> None:
    try:
        from core.security import audit_log
        audit_log.record(action, source="user", result="ok", detail=name)
    except Exception:  # noqa: BLE001
        pass


def main(argv=None, getpass_fn=None, out=print) -> int:
    import argparse
    import getpass
    ap = argparse.ArgumentParser(prog="python -m core.security.vault", description="Flexie encrypted key vault")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("set", help="store a key (the value is asked for, never echoed)")
    s.add_argument("name")
    sub.add_parser("list", help="list stored key names")
    d = sub.add_parser("delete", help="remove a key")
    d.add_argument("name")
    m = sub.add_parser("migrate", help="move keys from .env into the vault")
    m.add_argument("--env", default=None, help="path of the .env file (default: the project's)")
    args = ap.parse_args(argv)
    if not supported():
        out(NOT_SUPPORTED)
        return 2
    v = Vault()
    try:
        if args.cmd == "set":
            if not valid_name(args.name):
                out(f"Invalid key name {args.name!r}.")
                return 1
            value = (getpass_fn or getpass.getpass)(f"Value for {args.name} (hidden): ").strip()
            if not value:
                out("Empty value; nothing stored.")
                return 1
            v.set(args.name, value)
            _audit("vault.set", args.name)
            out(f"Stored {args.name} in {v.path}.")
        elif args.cmd == "list":
            names = v.names()
            out("\n".join(names) if names else "The vault is empty.")
        elif args.cmd == "delete":
            if v.delete(args.name):
                _audit("vault.delete", args.name)
                out(f"Deleted {args.name}.")
            else:
                out(f"{args.name} is not in the vault.")
                return 1
        elif args.cmd == "migrate":
            from utils.paths import PROJECT_ROOT
            n = migrate(args.env or os.path.join(PROJECT_ROOT, ".env"), v)
            if n:
                _audit("vault.migrate", f"{n} keys")
    except VaultError as e:
        out(f"Vault error: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
