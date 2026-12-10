"""Safe learning mode: Flexie learns from use without retraining a model or changing its own code.

Four things only: preferences (core/preferences.py, unchanged apart from the shared policy), corrections, skills, reflections.
Everything is advisory, bounded, visible in Settings > Memory and removable by "forget ...". See core/learning/policy.py
for the rules, and FLEXIE_LEARNING = off | shadow | on (default shadow: log what would be learned, change nothing).

``Learning`` is the one object the orchestrator talks to (``orch.learning``). Every method is safe to call in any mode and
never raises into a command.
"""
from __future__ import annotations

import logging
import re
import time

from core.learning import corrections, policy, reflections, skills
from core.learning.store import LearningStore

__all__ = ["Learning", "policy"]

logger = logging.getLogger("Flexie.Learning")

_FORGET_ALL = re.compile(r"^(?:ok(?:ay)?[, ]+)?(?:please\s+)?(?:forget|delete|erase|clear|wipe)\s+(?:absolutely\s+)?everything\s+(?:that\s+)?(?:you(?:'ve|\s+have)?\s+)?learn(?:ed|t)(?:\s+(?:about|from)\s+me)?[.!]?$", re.I)
_SET_MODE = re.compile(r"^(?:set\s+|switch\s+|turn\s+)?learning(?:\s+mode)?(?:\s+to|\s+is)?\s+(off|shadow|on)[.!]?$|^(?:turn\s+)(on|off)\s+(?:your\s+)?learning(?:\s+mode)?[.!]?$", re.I)
_ASK_MODE = re.compile(r"^(?:what(?:'s|\s+is)\s+)?(?:your\s+)?learning\s+mode[?.!]?$", re.I)
_ALWAYS = re.compile(r"^(?:yes|yeah|yep|ok(?:ay)?)?[, ]*(?:always|every\s+time|remember\s+that|do\s+that\s+(?:always|every\s+time))[.! ]*$|^(?:yes|yeah|yep)[.!]?$", re.I)
_YES_NAME = re.compile(r"^(?:yes|yeah|yep|sure|ok(?:ay)?)[, ]+(?:call\s+it|name\s+it|it'?s\s+called)\s+(.+)$", re.I)
_ASK_YES_TTL_S = 45.0


class Learning:
    def __init__(self, orch, store: LearningStore | None = None):
        self.orch = orch
        self.detector = corrections.Detector()
        self._offer: skills.Offer | None = None
        self._offered: set[int] = set()
        self._ask_yes: tuple[int, float] | None = None
        self._shown: dict[str, list[dict]] = {}           # step key -> reflections shown for the step in flight
        try:
            self.store = store or LearningStore()
            self.store.expire()
        except Exception as e:  # noqa: BLE001 - no database means no learning, never a broken start
            logger.warning("learning store unavailable: %s: %s", type(e).__name__, e)
            self.store = None

    # ------------------------------------------------------------ small helpers
    @property
    def mode(self) -> str:
        return policy.mode()

    def _say(self, text: str):
        try:
            self.orch.speak(text)
        except Exception as e:  # noqa: BLE001
            logger.debug("speak failed: %s", e)

    def _busy(self) -> bool:
        pending = getattr(self.orch, "_any_pending_question", None)
        try:
            return bool(pending()) if callable(pending) else False
        except Exception:  # noqa: BLE001
            return False

    def tainted(self) -> bool:
        return policy.is_tainted(self.orch)

    # ------------------------------------------------------------ before the command
    def intercept(self, cmd: str, source: str = "user", depth: int = 0, is_sub: bool = False):
        """True: handled here. A string: run that command instead. None: carry on as normal."""
        if source != "user" or depth or is_sub or not cmd or self.store is None:
            return None
        try:
            return self._intercept(cmd.strip())
        except Exception as e:  # noqa: BLE001
            logger.warning("learning intercept failed: %s: %s", type(e).__name__, e)
            return None

    def _intercept(self, c: str):
        if _FORGET_ALL.match(c):                                            # controls work in every mode
            counts = self.forget_all()
            total = sum(counts.values())
            self._say(f"Done. I forgot {total} learned item{'s' if total != 1 else ''}." if total else "I hadn't learned anything yet.")
            return True
        m = _SET_MODE.match(c)
        if m:
            value = (m.group(1) or m.group(2)).lower()
            policy.set_mode(value)
            self._say({"off": "Learning is off. I won't record or use anything new.",
                       "shadow": "Learning is in shadow mode: I note what I would learn but change nothing.",
                       "on": "Learning is on. I'll learn corrections and skills, and you can see or delete them in Settings, Memory."}[value])
            return True
        if _ASK_MODE.match(c):
            self._say(f"Learning mode is {self.mode}.")
            return True
        if self.mode == "off" or self._busy():
            return None

        if self._offer is not None:
            handled = self._answer_offer(c)
            if handled:
                return True
        if self.mode != "on":
            tail = corrections.parse_explicit(c)
            if tail:
                policy.shadow("explicit_correction", phrase=policy.generalise(c), tail=policy.generalise(tail))
            return None

        if self._ask_yes and time.monotonic() - self._ask_yes[1] <= _ASK_YES_TTL_S and _ALWAYS.match(c):
            rid, _ = self._ask_yes
            self._ask_yes = None
            if self.store.confirm_correction(rid):
                self._say("Okay, I'll remember that.")
                return True
        self._ask_yes = None
        if skills.is_list_request(c):
            names = [s["name"] for s in self.store.skills()]
            self._say("I have these skills: " + ", ".join(names) + "." if names else "You haven't saved any skills yet.")
            return True
        skill = skills.match(self.store.skills(), c)
        if skill is not None:
            skills.replay(self.orch, skill, self.store)
            return True
        tail = corrections.parse_explicit(c)
        if tail and policy.check_text(tail, tainted=self.tainted()) and self.detector.start_explicit(tail):
            return tail
        return None

    # ------------------------------------------------------------ after the command
    def observe(self, cmd: str, intent: str | None, ok: bool, source: str = "user", error: str | None = None):
        """Called once per finished user command. Learns a correction if this turn completed one."""
        if self.store is None or self.mode == "off":
            return
        try:
            tainted = self.tainted()
            cand = self.detector.observe(corrections.Turn(cmd, intent, ok, time.time(), tainted, source))
            if not ok and not tainted and intent not in (None, "unknown", "conversational") and source == "user":
                self.on_step_failed(intent, error or "")
            if cand is None:
                return
            if not (policy.check_text(cand.phrase) and policy.check_capability(cand.capability)):
                policy.shadow("correction_rejected", phrase=policy.generalise(cand.phrase), capability=cand.capability)
                return
            if self.mode != "on":
                policy.shadow("correction", phrase=policy.generalise(cand.phrase), capability=cand.capability, via=cand.source)
                return
            row = self.store.add_correction(policy.generalise(cand.phrase), cand.capability, None, cand.source)
            if cand.source == "explicit" and not row["confirmed"]:
                self._ask_yes = (row["id"], time.monotonic())
                self._say(f"Got it. Should I always treat \"{cand.phrase[:60]}\" like that? Say yes, always.")
        except Exception as e:  # noqa: BLE001
            logger.warning("learning observe failed: %s: %s", type(e).__name__, e)

    # ------------------------------------------------------------ using corrections
    def route_hint(self, cmd: str):
        """(intent, confidence <= 0.9) for a tie-break when the keyword router is unsure. Only in 'on' mode."""
        if self.store is None or self.mode != "on":
            return None
        try:
            hit = corrections.best_route(self.store, cmd)
            if hit is None:
                return None
            self.store.touch_correction(hit[2])
            return hit[0], hit[1]
        except Exception:  # noqa: BLE001
            return None

    def prompt_hint(self, cmd: str) -> str:
        """Few-shot text for the decision / agent / translator prompt ('' unless mode is on)."""
        if self.store is None or self.mode != "on":
            return ""
        return corrections.hint_block(self.store, cmd)

    # ------------------------------------------------------------ reflections
    def on_step_failed(self, step_key: str, error: str):
        if self.store is None or self.mode == "off" or not step_key or self.tainted():
            return
        try:
            if error and policy.has_secret(error):
                return
            if self.mode == "on":
                reflections.outcome(self.store, self._shown.pop(step_key, []), False)
                reflections.reflect(self.store, step_key, error or "")
            else:
                lesson = reflections.lesson_for(step_key, error or "")
                if lesson:
                    policy.shadow("reflection", step=step_key, lesson=lesson)
        except Exception as e:  # noqa: BLE001
            logger.debug("reflection failed: %s", e)

    def on_step_ok(self, step_key: str):
        if self.store is None or self.mode != "on":
            return
        reflections.outcome(self.store, self._shown.pop(step_key, []), True)

    def step_hint(self, step_key: str) -> str:
        if self.store is None or self.mode != "on" or not step_key:
            return ""
        rows = reflections.hints(self.store, step_key)
        if rows:
            self._shown[step_key] = rows
        return reflections.hint_block(rows)

    # ------------------------------------------------------------ skills
    def offer_skill(self, steps: list[str], trigger: str, ok: bool):
        """Ask once to save a plan that just fully succeeded. Safe to call from the workflow executor."""
        if self.store is None or self.mode == "off" or self._offer is not None:
            return
        try:
            if not skills.eligible(steps, self.tainted(), ok):
                return
            key = hash(tuple(policy.normalise(s) for s in steps))
            if key in self._offered or self.store.counts()["skills"] >= policy.MAX_SKILLS:
                return
            self._offered.add(key)
            if len(self._offered) > 200:
                self._offered.clear()
            if self.mode != "on":
                policy.shadow("skill_offer", steps=[policy.generalise(s) for s in steps])
                return
            self._offer = skills.Offer(list(steps), trigger)
            self._say("Want me to save this as a skill? What should I call it?")
        except Exception as e:  # noqa: BLE001
            logger.debug("skill offer failed: %s", e)

    def _answer_offer(self, c: str) -> bool:
        offer = self._offer
        if offer is None or offer.expired:
            self._offer = None
            return False
        if offer.stage == "ask":
            m = _YES_NAME.match(c)
            if m and skills.clean_name(m.group(1)):
                return self._save_skill(offer, skills.clean_name(m.group(1)))
            if skills.is_yes(c):
                offer.stage = "name"
                self._say("What should I call it?")
                return True
            self._offer = None
            if skills.is_no(c):
                self._say("Okay, I won't save it.")
                return True
            return False                                                   # something else entirely: run it normally
        if skills.is_no(c):
            self._offer = None
            self._say("Okay, I won't save it.")
            return True
        name = skills.clean_name(c)
        if name is None:
            self._say("I can't use that as a name. Say another one, or say cancel.")
            return True
        return self._save_skill(offer, name)

    def _save_skill(self, offer: skills.Offer, name: str) -> bool:
        self._offer = None
        steps = skills.clean_steps(offer.steps)
        if len(steps) < 2:
            self._say("I couldn't save that one safely, so I skipped it.")
            return True
        triggers = [policy.generalise(offer.trigger)] if offer.trigger and policy.check_text(offer.trigger) else []
        self.store.add_skill(name, triggers, steps)
        self._say(f"Saved. Say 'run {name}' to use it. Each step will still ask before anything risky.")
        return True

    # ------------------------------------------------------------ visibility and forgetting
    def snapshot(self) -> dict:
        if self.store is None:
            return {"mode": self.mode, "corrections": [], "skills": [], "reflections": []}
        return {"mode": self.mode, **self.store.snapshot()}

    def delete(self, table: str, rid: int) -> bool:
        return bool(self.store and self.store.delete(table, rid))

    def forget(self, target: str) -> dict[str, int]:
        """Called by MemoryFacade.forget. Per-table counts."""
        if self.store is None:
            return {}
        self._ask_yes = None
        self._offer = None
        return self.store.forget_matching(target)

    def forget_all(self) -> dict[str, int]:
        self._ask_yes = None
        self._offer = None
        self._shown.clear()
        self.detector = corrections.Detector()
        return self.store.clear() if self.store is not None else {}
