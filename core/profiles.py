"""Runtime profiles: one word that sets several switches at once ("switch to privacy profile").

Built-ins: balanced (today's defaults), privacy, fast, offline, battery. A profile is a list of overrides:

* ``env``    - an os.environ variable (FLEXIE_STT, FLEXIE_LOCAL_FIRST, ...), read live by most modules;
* ``config`` - a live ``utils.config.Config`` attribute (LOCAL_FIRST, ACTIVE_PROVIDER, OLLAMA_MODEL, ...);
* ``module`` - a module-level constant of a background loop (proactive / monitors tick intervals).

Applying a profile first puts back every value an earlier profile changed (the value from before ANY profile
was applied, remembered per key), then sets the new ones, so profiles never pile up. Nothing is written to .env or
to Config's source: the choice is saved to data_file("flexie_profile.json") and re-applied at the next start
(core/features/profiles.py does that on load, before the startup hooks such as Telegram run).

Profiles are NOT personality modes (core/modes.py: professional, developer, ...); those change how Flexie talks.

Named presets bundle engine / model / channel settings, chosen from detected hardware.
"""
from __future__ import annotations

import importlib
import json
import logging
import os
import sys
import threading
import time
from dataclasses import dataclass, field

logger = logging.getLogger("Flexie.Profiles")

DEFAULT = "balanced"
STATE_NAME = "flexie_profile.json"


@dataclass
class Override:
    kind: str                 # env | config | module | orch
    key: str                  # env var / Config attr / "module.path:ATTR" / "voice.speech_mode" on the orchestrator
    value: object
    label: str                # what it means, spoken
    live: bool = True         # False: saved now, takes effect after a restart


@dataclass
class Profile:
    name: str
    summary: str
    notes: list = field(default_factory=list)


PROFILES: dict[str, Profile] = {
    "balanced": Profile("balanced", "today's defaults: local model first when it is running, cloud otherwise"),
    "privacy": Profile("privacy", "speech and answers stay on this PC where possible; Telegram off",
                       ["Web searches only open your own browser; no cloud search API is used."]),
    "fast": Profile("fast", "cloud models first, shorter replies and shorter history for quicker answers"),
    "offline": Profile("offline", "like privacy, and no cloud AI at all: only the local Ollama model answers",
                       ["Mail, weather and web pages still use the network when you ask for them."]),
    "battery": Profile("battery", "a lighter local model and background checks half as often"),
}

ALIASES = {"default": "balanced", "normal": "balanced", "standard": "balanced", "private": "privacy",
           "speed": "fast", "quick": "fast", "performance": "fast", "no internet": "offline", "local": "offline",
           "power saving": "battery", "power saver": "battery", "eco": "battery", "low power": "battery",
           "battery saver": "battery"}

# Background loop intervals the battery profile doubles (module constants read on every tick).
BATTERY_SCALED = (("core.features.proactive", "TICK_SECONDS", "proactive alert check"),
                  ("core.features.proactive", "MAIL_EVERY_SECONDS", "proactive mail check"),
                  ("core.features.monitors", "LOOP_TICK_S", "page monitor loop"))


# ------------------------------------------------------------------------------------------------------ helpers
def _config():
    try:
        from utils.config import Config  # noqa: PLC0415
        return Config
    except Exception:  # noqa: BLE001
        return None


def _kokoro_ok() -> bool:
    try:
        from interface import offline_speech as osp  # noqa: PLC0415
        return bool(osp.kokoro_available())
    except Exception:  # noqa: BLE001
        return False


def _pick_local_model(light: bool) -> str:
    """An installed model that fits (the light one for battery); "" when Ollama is down or nothing fits."""
    try:
        from core import model_catalog as mc  # noqa: PLC0415
        return mc.recommended_ollama_model("tools", light=light)
    except Exception as e:  # noqa: BLE001
        logger.debug("local model pick failed: %s", e)
        return ""


def resolve(name: str) -> str | None:
    n = (name or "").strip().lower()
    n = n[:-len(" profile")] if n.endswith(" profile") else n
    if n in PROFILES:
        return n
    return ALIASES.get(n)


# ------------------------------------------------------------------------------------------------- overrides
def _speech_local(overrides: list, kokoro: bool) -> None:
    overrides.append(Override("env", "FLEXIE_STT", "local", "speech recognition runs locally (faster-whisper)"))
    if kokoro:
        overrides.append(Override("env", "FLEXIE_TTS", "local", "voice is the local Kokoro voice"))
    else:
        overrides += [Override("env", "FLEXIE_TTS_MODE", "sapi",
                               "voice is the offline Windows voice (Kokoro is not installed)"),
                      Override("orch", "voice.speech_mode", "sapi", "")]


def _local_first(overrides: list) -> None:
    overrides += [
        Override("env", "FLEXIE_LOCAL_FIRST", "1", "local model answers first"),
        Override("config", "LOCAL_FIRST", True, ""),
        Override("env", "FLEXIE_AGENT_LOCAL_FIRST", "1", "the agent asks the local model first"),
    ]


def _telegram_off(overrides: list) -> None:
    overrides.append(Override("env", "TELEGRAM_BOT_TOKEN", "", "Telegram channel off"))


def _model(overrides: list, model: str, light: bool) -> None:
    if model:
        what = "lighter local model" if light else "local model"
        overrides += [Override("env", "OLLAMA_MODEL", model, f"{what}: {model}"),
                      Override("config", "OLLAMA_MODEL", model, "")]


def build(name: str, kokoro: bool | None = None, local_model: str | None = None, config=None) -> list[Override]:
    """The overrides of profile ``name``. ``kokoro`` / ``local_model`` are looked up when None (tests pass them)."""
    name = resolve(name) or DEFAULT
    out: list[Override] = []
    if name == "balanced":
        return out
    if name in ("privacy", "offline"):
        _speech_local(out, _kokoro_ok() if kokoro is None else kokoro)
        _local_first(out)
        _telegram_off(out)
        _model(out, _pick_local_model(False) if local_model is None else local_model, light=False)
        if name == "offline":
            out += [Override("env", "ACTIVE_PROVIDER", "ollama", "cloud AI providers are never called"),
                    Override("config", "ACTIVE_PROVIDER", "ollama", ""),
                    Override("env", "FLEXIE_ENGINE", "ollama", "engine: Ollama only"),
                    Override("config", "ENGINE", "ollama", ""),
                    Override("env", "FLEXIE_OFFLINE", "1", "")]
        return out
    if name == "fast":
        cfg = config if config is not None else _config()
        caps = dict(getattr(cfg, "MODE_MAX_TOKENS", {}) or {}) if cfg is not None else {}
        short = {k: (400 if v is None else min(int(v), 400)) for k, v in caps.items()} or {"professional": 400}
        out += [Override("env", "FLEXIE_LOCAL_FIRST", "0", "cloud models answer first"),
                Override("config", "LOCAL_FIRST", False, ""),
                Override("env", "FLEXIE_AGENT_LOCAL_FIRST", "0", ""),
                Override("env", "FLEXIE_CHEAP_FIRST_ENABLED", "1", "cheapest capable cloud model first"),
                Override("config", "CHEAP_FIRST_ENABLED", True, ""),
                Override("config", "MODE_MAX_TOKENS", short, "replies capped at about 400 tokens"),
                Override("env", "FLEXIE_CONVERSATION_HISTORY_TURNS", "4", "remembers the last 4 exchanges"),
                Override("config", "CONVERSATION_HISTORY_TURNS", 4, ""),
                Override("env", "FLEXIE_LLM_REQUEST_TIMEOUT", "5", "gives up on a slow provider after 5 seconds"),
                Override("config", "LLM_REQUEST_TIMEOUT", 5.0, "")]
        return out
    if name == "battery":
        _model(out, _pick_local_model(True) if local_model is None else local_model, light=True)
        for mod, attr, label in BATTERY_SCALED:
            out.append(Override("module", f"{mod}:{attr}", ("x", 2), f"{label} half as often"))
        out.append(Override("env", "FLEXIE_PREWARM_BROWSER", "0", "browser no longer pre-started", live=False))
        return out
    return out


# --------------------------------------------------------------------------------------------- runtime apply
_lock = threading.RLock()
_baseline: dict[tuple[str, str], object] = {}        # (kind, key) -> value before any profile; _MISSING if unset
_active: dict = {"name": DEFAULT}
_MISSING = object()
_orch_ref: dict = {"orch": None}


def _orch_target(key: str):
    """(object, attr) for an "orch" override such as voice.speech_mode, or (None, attr) without an orchestrator."""
    path, attr = key.rsplit(".", 1)
    obj = _orch_ref["orch"]
    for part in path.split(".") if obj is not None else ():
        obj = getattr(obj, part, None)
        if obj is None:
            break
    return obj, attr


def _get(kind: str, key: str, config=None):
    if kind == "env":
        return os.environ.get(key, _MISSING)
    if kind == "config":
        cfg = config if config is not None else _config()
        return getattr(cfg, key, _MISSING) if cfg is not None else _MISSING
    if kind == "orch":
        obj, attr = _orch_target(key)
        return getattr(obj, attr, _MISSING) if obj is not None else _MISSING
    mod, attr = key.split(":", 1)
    m = sys.modules.get(mod)
    if m is None:
        try:
            m = importlib.import_module(mod)
        except Exception:  # noqa: BLE001
            return _MISSING
    return getattr(m, attr, _MISSING)


def _set(kind: str, key: str, value, config=None) -> None:
    if kind == "env":
        if value is _MISSING:
            os.environ.pop(key, None)
        else:
            os.environ[key] = str(value)
        return
    if kind == "config":
        cfg = config if config is not None else _config()
        if cfg is not None and value is not _MISSING:
            setattr(cfg, key, value)
        return
    if kind == "orch":
        obj, attr = _orch_target(key)
        if obj is not None and value is not _MISSING and hasattr(obj, attr):
            setattr(obj, attr, value)
        return
    mod, attr = key.split(":", 1)
    m = sys.modules.get(mod)
    if m is not None and value is not _MISSING:
        setattr(m, attr, value)


def _resolve_value(ov: Override, base):
    if isinstance(ov.value, tuple) and len(ov.value) == 2 and ov.value[0] == "x":
        return base * ov.value[1] if isinstance(base, (int, float)) else _MISSING
    return ov.value


def _restore_baseline(config=None) -> None:
    for (kind, key), value in _baseline.items():
        _set(kind, key, value, config)


def _set_overrides(overrides: list[Override], config=None) -> None:
    for ov in overrides:
        k = (ov.kind, ov.key)
        if k not in _baseline:
            base = _get(ov.kind, ov.key, config)
            if ov.kind == "orch" and base is _MISSING:
                continue                        # no orchestrator yet: the startup hook applies it later
            _baseline[k] = base
        val = _resolve_value(ov, _baseline[k])
        if val is not _MISSING:
            _set(ov.kind, ov.key, val, config)


def _stop_telegram() -> bool:
    tb = sys.modules.get("core.features.telegram_bot")
    bot = getattr(tb, "_BOT", None) if tb is not None else None
    if bot is None:
        return False
    try:
        bot.stop()
        tb._BOT = None                      # get_bot() re-reads the (now empty) token
        return True
    except Exception:  # noqa: BLE001
        return False


def _reload_live(orch, overrides: list[Override], config=None) -> None:
    """brain.reload_providers() re-reads .env into Config; our config overrides are re-asserted afterwards."""
    brain = getattr(orch, "brain", None) if orch is not None else None
    if brain is not None and hasattr(brain, "reload_providers"):
        try:
            brain.reload_providers()
        except Exception as e:  # noqa: BLE001
            logger.debug("reload_providers failed: %s", e)
    for ov in overrides:
        if ov.kind == "config":
            val = _resolve_value(ov, _baseline.get((ov.kind, ov.key), _MISSING))
            if val is not _MISSING:
                _set(ov.kind, ov.key, val, config)


@dataclass
class ApplyResult:
    name: str
    previous: str
    changed: list            # spoken labels that apply now
    restart: list            # spoken labels that need a restart
    notes: list
    model: str = ""


def _labels(overrides: list[Override]) -> tuple[list[str], list[str]]:
    now, later = [], []
    for ov in overrides:
        if ov.label:
            (now if ov.live else later).append(ov.label)
    return now, later


def apply(name: str, orch=None, persist: bool = True, overrides: list[Override] | None = None,
          config=None, path: str | None = None) -> ApplyResult:
    """Switch to profile ``name`` now (and at every start when ``persist``). Raises ValueError for an unknown name."""
    canonical = resolve(name)
    if canonical is None:
        raise ValueError(f"unknown profile: {name}")
    ovs = build(canonical, config=config) if overrides is None else overrides
    with _lock:
        if orch is not None:
            _orch_ref["orch"] = orch
        previous = _active["name"]
        prev_restart = dict(_active.get("restart", {}))
        _restore_baseline(config)
        _set_overrides(ovs, config)
        _active["name"] = canonical
        _active["restart"] = {ov.key: ov.label for ov in ovs if not ov.live}
    _reload_live(orch, ovs, config)
    notes = list(PROFILES[canonical].notes)
    now, later = _labels(ovs)
    telegram_off = any(ov.key == "TELEGRAM_BOT_TOKEN" for ov in ovs)
    if telegram_off and _stop_telegram():
        now = [("Telegram channel stopped" if x == "Telegram channel off" else x) for x in now]
    if not telegram_off and previous in ("privacy", "offline"):
        later.append("Telegram is back (or say turn on telegram now)")
    for key, label in prev_restart.items():
        if key not in _active["restart"]:
            later.append(f"undo: {label}")
    model = next((str(ov.value) for ov in ovs if ov.kind == "config" and ov.key == "OLLAMA_MODEL"), "")
    if canonical in ("privacy", "offline", "battery") and not model:
        notes.append("No installed Ollama model fits, so the local model was left as it is.")
    if persist:
        save(canonical, model=model, path=path)
    return ApplyResult(canonical, previous, now, later, notes, model)


# ----------------------------------------------------------------------------------------------- persistence
def state_path() -> str:
    from utils.paths import data_file  # noqa: PLC0415
    return data_file(STATE_NAME)


def save(name: str, model: str = "", path: str | None = None) -> bool:
    path = path or state_path()
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"profile": name, "ollama_model": model, "saved_at": int(time.time())}, f)
        os.replace(tmp, path)
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("could not save profile: %s", e)
        return False


def load(path: str | None = None) -> dict:
    path = path or state_path()
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def saved_profile(path: str | None = None) -> str:
    return resolve(str(load(path).get("profile") or "")) or DEFAULT


def restore(orch=None, path: str | None = None, config=None) -> str:
    """Re-apply the saved profile at start. Fast: no hardware or Ollama probe (the saved model name is reused)."""
    data = load(path)
    name = resolve(str(data.get("profile") or "")) or DEFAULT
    if name == DEFAULT:
        return DEFAULT
    model = str(data.get("ollama_model") or "")
    ovs = build(name, local_model=model, config=config)
    try:
        apply(name, orch=orch, persist=False, overrides=ovs, config=config)
    except Exception as e:  # noqa: BLE001
        logger.warning("could not restore profile %s: %s", name, e)
        return DEFAULT
    return name


def current() -> str:
    return _active["name"]


def _reset_for_tests(config=None) -> None:
    with _lock:
        _restore_baseline(config)
        _baseline.clear()
        _active.clear()
        _active["name"] = DEFAULT
        _active["restart"] = {}
        _orch_ref["orch"] = None


# ---------------------------------------------------------------------------------------------------- speech
def _join(items: list[str]) -> str:
    items = [i for i in items if i]
    if len(items) <= 1:
        return "".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def describe(name: str | None = None) -> str:
    """ "what profile am I using" """
    name = resolve(name or current()) or DEFAULT
    p = PROFILES[name]
    others = ", ".join(n for n in PROFILES if n != name)
    if name == DEFAULT:
        return (f"You're on the balanced profile: {p.summary}. "
                f"Other profiles: {others}. Say, for example, switch to privacy profile.")
    labels = [ov.label for ov in build(name, kokoro=_kokoro_ok(), local_model=_active_model(), config=_config())
              if ov.label]
    return f"You're on the {name} profile: {p.summary}. That means {_join(labels)}. Other profiles: {others}."


def _active_model() -> str:
    cfg = _config()
    return str(getattr(cfg, "OLLAMA_MODEL", "") or "") if ("config", "OLLAMA_MODEL") in _baseline else ""


def describe_result(res: ApplyResult) -> str:
    if res.name == res.previous and res.name == DEFAULT:
        head = "You're already on the balanced profile, so everything is at its defaults."
    elif res.name == DEFAULT:
        head = f"Switched from the {res.previous} profile back to balanced; everything is at its defaults again."
    else:
        head = f"Switched to the {res.name} profile."
        if res.changed:
            head += f" Now: {_join(res.changed)}."
    if res.restart:
        head += f" After a restart: {_join(res.restart)}."
    for n in res.notes:
        head += " " + n
    return head
