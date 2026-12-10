"""Voice commands for runtime profiles (core/profiles.py) and the local-model recommendation (core/model_catalog.py).

    "switch to privacy profile", "use fast profile", "go back to balanced profile"   -> profile_switch
    "what profile am I using", "which profile is on", "list profiles"                 -> profile_status
    "which local model should I use", "recommend a local model", "what's my gpu"     -> local_model_advice

Profiles always say "profile": the personality modes ("switch to developer mode", core/modes.py) are untouched.
The saved profile (data/flexie_profile.json) is re-applied when this module loads, i.e. before the startup hooks
(Telegram, proactive alerts) run, and once more with the orchestrator so live objects such as the voice follow it.

Named presets plus a hardware-based model suggestion.
"""
from __future__ import annotations

import logging
import re
import sys

from core import profiles
from core.feature_registry import on_startup, register

logger = logging.getLogger("Flexie.ProfilesFeature")

_LEAD = r"^(?:(?:hey|ok|okay|please|flexie|can you|could you|would you|will you|now)[\s,]+)*"
_NAMES = sorted(set(profiles.PROFILES) | set(profiles.ALIASES), key=len, reverse=True)
_NAME = r"(?P<name>" + "|".join(re.escape(n) for n in _NAMES) + r")"
_VERB = r"(?:switch|change|set|go|move|put|flip|turn)\s+(?:me\s+|it\s+|yourself\s+|flexie\s+)?(?:back\s+)?(?:over\s+)?(?:to|into|onto|on)"

SWITCH_PATTERNS = [
    (_LEAD + _VERB + r"\s+(?:the\s+|my\s+)?" + _NAME + r"\s+profile\b", 0.97),
    (_LEAD + r"(?:use|enable|activate|apply|load|start|turn\s+on)\s+(?:the\s+|my\s+)?" + _NAME + r"\s+profile\b", 0.97),
    (_LEAD + _NAME + r"\s+profile\s+(?:on|please|now)\b", 0.95),
    (_LEAD + r"(?:switch|change)\s+(?:the\s+|my\s+)?profile\s+to\s+(?:the\s+)?" + _NAME + r"\b", 0.97),
]
STATUS_PATTERNS = [
    (_LEAD + r"(?:what|which)\s+profile\s+(?:am\s+i|are\s+you|are\s+we|is)\s+(?:using|on|in|running|active|set|enabled)\b", 0.97),
    (_LEAD + r"(?:what(?:'s|\s+is)|which\s+is)\s+(?:the\s+|my\s+)?(?:current|active)\s+profile\b", 0.97),
    (_LEAD + r"(?:list|show|what\s+are)\s+(?:the\s+|my\s+|your\s+|all\s+)?(?:available\s+)?profiles\b", 0.95),
    (_LEAD + r"(?:what|which)\s+profiles\s+(?:are\s+there|do\s+you\s+have|can\s+i\s+use)\b", 0.95),
]
ADVICE_PATTERNS = [
    (_LEAD + r"(?:which|what)\s+(?:local|ollama|offline)\s+model\s+(?:should|could|can)\s+i\s+(?:use|run|pull)\b", 0.96),
    (_LEAD + r"(?:recommend|suggest)\s+(?:me\s+)?(?:a|the\s+best)\s+(?:local|ollama|offline)\s+model\b", 0.96),
    (_LEAD + r"(?:what(?:'s|\s+is)\s+)?(?:the\s+)?best\s+(?:local|ollama|offline)\s+model\s+for\s+(?:this|my)\s+"
             r"(?:pc|laptop|computer|machine|hardware|gpu)\b", 0.96),
    (_LEAD + r"(?:what(?:'s|\s+is)\s+my\s+(?:gpu|graphics\s+card|vram)|how\s+much\s+vram\s+do\s+i\s+have)\b", 0.95),
    (_LEAD + r"(?:is|does)\s+(?:my|the)\s+local\s+model\s+(?:fit|a\s+good\s+fit|right)\b", 0.95),
]


def _name_from(command: str) -> str | None:
    low = (command or "").lower()
    for rx, _c in SWITCH_PATTERNS:
        mt = re.search(rx, low, re.I)
        if mt:
            return profiles.resolve(mt.group("name"))
    return None


def handle_switch(orch, command: str) -> bool:
    name = _name_from(command)
    if name is None:
        orch.speak("Which profile? I have " + ", ".join(profiles.PROFILES) + ".")
        return True
    res = profiles.apply(name, orch=orch)
    orch.speak(profiles.describe_result(res))
    return True


def handle_status(orch, command: str) -> bool:
    orch.speak(profiles.describe())
    return True


def advice_text(hw=None, installed=True) -> str:
    from core import model_catalog as mc  # noqa: PLC0415
    from core.inference import hardware  # noqa: PLC0415
    hw = hardware.get_hardware() if hw is None else hw
    if installed is True:
        installed = mc.installed_models()
    rec = mc.recommend(hw, "tools", installed or [])
    text = f"This PC: {hardware.describe(hw)}. " + mc.describe_recommendation(rec)
    fit = mc.fit_report(hw=hw, installed=installed, task="tools")
    if fit["status"] == "no_ollama":
        text += " Ollama isn't running, so I can't see which models are installed."
    elif fit["status"] != "good":
        text += f" Your configured local model: {fit['detail']}."
        if fit.get("better"):
            text += f" Switching to {fit['better']} would suit this PC better; the privacy profile does that for you."
    else:
        text += f" Your configured model {fit['model']} is a good fit."
    return text


def handle_advice(orch, command: str) -> bool:
    orch.speak(advice_text())
    return True


register("profile_switch", handle_switch, SWITCH_PATTERNS, effect="write",
         summary="switch Flexie's runtime profile (privacy, fast, balanced, offline, battery)",
         example="switch to privacy profile")
register("profile_status", handle_status, STATUS_PATTERNS, effect="read",
         summary="say which runtime profile is active and what it changes", example="what profile am I using")
register("local_model_advice", handle_advice, ADVICE_PATTERNS, effect="read",
         summary="recommend the best local Ollama model for this PC's GPU/RAM", example="which local model should I use")


# --------------------------------------------------------------------------------------------- saved profile
def _startup(orch) -> None:
    """Re-apply with the orchestrator, so live objects (voice engine) follow the saved profile too."""
    if profiles.saved_profile() != profiles.DEFAULT:
        profiles.restore(orch)


if "pytest" not in sys.modules:          # tests must never pick up the user's saved profile
    try:
        _restored = profiles.restore()
        if _restored != profiles.DEFAULT:
            logger.info("profile %s restored", _restored)
    except Exception as e:  # noqa: BLE001
        logger.warning("profile restore skipped: %s", e)
    on_startup("profiles", _startup)
