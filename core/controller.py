import json
import logging
import os
import re
import threading
import time

from core.danger_gate import DangerGate
from core.safety import SafetyGuard
from core.telemetry import Telemetry
from core.tool_registry import PermissionLevel
from engines.long_term_memory import GlobalMemory
from utils.config import Config
from utils.lazy import LazyModule

pyautogui = LazyModule("pyautogui")  # imported on first use (~1 s)


_FORGET_APPROVALS = re.compile(r"^(?:please\s+)?(?:forget|clear|reset|delete|remove)\s+(?:all\s+)?(?:my\s+|the\s+)?"
                               r"(?:remembered\s+|saved\s+)?(?:approvals?|permissions?|always\s+allow(?:s|ed)?)\b")
_LIST_APPROVALS = re.compile(r"^(?:what\s+(?:have\s+i|did\s+i)\s+(?:always\s+)?(?:allowed|approved)|(?:list|show|read)\s+(?:me\s+)?"
                             r"(?:my\s+)?(?:remembered\s+|saved\s+)?approvals?)\b")


class FlexieController:
    """The Agentic Exoskeleton. Wraps the Orchestrator with Production layers."""
    def __init__(self, orchestrator, original_handle):
        self.orch = orchestrator
        self.original_handle = original_handle
        self.telemetry = Telemetry()
        self.safety = SafetyGuard()
        self.danger_gate = DangerGate()
        self.permission_system = getattr(self.orch, "permission_system", None)
        self.long_term = GlobalMemory()
        self.logger = logging.getLogger("Flexie.Controller")

        # P0 Feature 1: Continuous Conversation Mode
        self.last_command_time = time.time()
        threading.Thread(target=self._conversation_watchdog, daemon=True).start()

        # Danger Gate: command awaiting explicit user confirmation (or None)
        self.pending_confirmation = None
        self.pending_request_id = None   # id of the approval request this confirmation answers
        self.pending_since = 0.0         # monotonic time the question was asked

        # P0 Feature 2: Workspace Memory
        self.workspace_state = {
            "current_app": None,
            "current_project": None,
            "current_file": None
        }

        # Mode States
        self.dictation_active = False
        self.meeting_active = False

        # Load Macros
        self.macros = self._load_macros()

    def _save_meeting_summary(self, summary) -> bool:
        """Write the meeting summary to <workspace>/flexie_meeting_summary.md; False if it could not be saved.

        UTF-8 on purpose: the Windows default (cp1252) cannot encode the arrows, bullets and emoji
        that LLM summaries routinely contain, which used to crash the write and lose the summary.
        """
        try:
            from utils.paths import data_file
            out_path = data_file(os.path.join("workspace", "flexie_meeting_summary.md"))
            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(str(summary))
            return True
        except OSError as e:
            logging.warning("[controller] could not save meeting summary: %s", e)
            return False

    def _load_macros(self):
        try:
            if os.path.exists("macros.json"):
                with open("macros.json", encoding="utf-8") as f:
                    return json.load(f)
        except Exception as _e:
            logging.debug("[core/controller.py:52] Swallowed exception: %s: %s", type(_e).__name__, _e)
            pass
        return {
            "start coding mode": ["open vscode", "open browser"],
            "research mode": ["open browser", "new tab"]
        }

    def _conversation_watchdog(self):
        while True:
            time.sleep(5)
            if self._expire_pending():
                try:
                    self.orch.speak("That confirmation timed out, so I did not run it.")
                except Exception:  # noqa: BLE001
                    pass
            busy = bool(getattr(self.orch, "is_processing", False)) or bool(self.pending_confirmation)
            if self.orch.active and not busy and (time.time() - max(self.last_command_time,
                                                                    getattr(self.orch, "last_command_time", 0.0)) > 30):
                self.orch.active = False
                # Never let a stale confirmation silently expire into an
                # unrelated future command being mistaken for "confirm".
                self._clear_pending(reject=True)
                if not self.dictation_active and not self.meeting_active:
                    self.logger.info("Session closed due to inactivity.")

    PENDING_TTL_SECONDS = 60.0

    def _clear_pending(self, reject: bool = False) -> None:
        rid = self.pending_request_id
        self.pending_confirmation = None
        self.pending_request_id = None
        if reject and rid and self.permission_system:
            self.permission_system.reject_request(rid)

    def _expire_pending(self) -> bool:
        """Drop a confirmation question nobody answered in time, so a stray 'ok' said much
        later can never execute an old, forgotten delete."""
        if self.pending_confirmation and time.monotonic() - self.pending_since > self.PENDING_TTL_SECONDS:
            self.logger.info("Pending confirmation expired: %r", self.pending_confirmation)
            self._clear_pending(reject=True)
            return True
        return False

    def _smart_followup(self, command: str) -> str:
        cmd_lower = command.lower()

        # Track Workspace Memory
        if "open vscode" in cmd_lower or "open visual studio" in cmd_lower:
            self.workspace_state["current_app"] = "VSCode"
        elif "open youtube" in cmd_lower:
            self.workspace_state["current_app"] = "YouTube"
        elif "open browser" in cmd_lower or "open chrome" in cmd_lower:
            self.workspace_state["current_app"] = "Browser"

        # Smart Follow-up Preprocessor
        if "search" in cmd_lower and "youtube" not in cmd_lower and self.workspace_state["current_app"] == "YouTube":
            return command + " on YouTube"
        if "explain this file" in cmd_lower and self.workspace_state["current_project"]:
            return command + f" in {self.workspace_state['current_project']}"

        return command

    def execute(self, command: str, *args, **kwargs):
        result = self._execute(command, *args, **kwargs)
        if kwargs.get("source", "user") == "user" and not kwargs.get("is_subcommand"):
            try:
                from core import persist_state
                persist_state.save(self.orch)       # a sent draft or answered question must not come back after a restart
            except Exception as _e:  # noqa: BLE001
                self.logger.debug("session state not saved: %s", _e)
        return result

    def _execute(self, command: str, *args, **kwargs):
        """Processes a command through the safety and telemetry pipeline.

        Extra arguments (is_subcommand, silent, source, depth) belong to the wrapped
        orchestrator handler and are forwarded unchanged. Dropping them made planned
        sub-steps look like fresh top-level commands and re-planned them recursively.
        """
        self.last_command_time = time.time()
        self._handler_args = (args, kwargs)

        # Who is speaking: queue items from automations, schedules, macros or a retired worker, and the agent's own
        # sub-commands, must never be taken as the user's answer to an open question ("yes", "send it", "cancel").
        source = str(kwargs.get("source") or getattr(command, "source", "") or "user")
        from_user = source == "user" and not kwargs.get("is_subcommand")
        self._cmd_source = source
        if from_user:
            # DANGER GATE: an earlier high-impact command awaits user confirmation.
            if self.pending_confirmation and self._expire_pending():
                self.orch.speak("That confirmation timed out, so I did not run it.")
            if self.pending_confirmation:
                return self._handle_confirmation(command)

            # "forget my approvals" / "what have I always allowed": manage remembered approvals by voice
            low = command.lower().strip()
            if _FORGET_APPROVALS.match(low):
                n = self.clear_approval_rules()
                self.orch.speak(f"Done. I forgot {n} remembered approval{'s' if n != 1 else ''}, so I'll ask again."
                                if n else "There were no remembered approvals to forget.")
                return "executed"
            if _LIST_APPROVALS.match(low):
                rules = self.list_approval_rules()
                if not rules:
                    self.orch.speak("You haven't told me to always allow or always refuse anything.")
                else:
                    parts = [f"{'always allow' if r.get('decision') == 'always_allow' else 'never allow'} {r['signature'].split(':', 1)[-1]}"
                             for r in rules[:6]]
                    self.orch.speak("Remembered: " + "; ".join(parts) + ". Say forget my approvals to clear them.")
                return "executed"

            # "Did you mean ...?" from a moderate-confidence route: the next message answers it.
            from core.clarify import handle_reply as _clarify_reply
            reply = _clarify_reply(self.orch, command)
            if reply is not None:
                return reply

            # Staged email: "send it" / "cancel" / "change it to ..." answer the draft Flexie just read back.
            from core.handlers.mail import handle_pending_mail_reply
            reply = handle_pending_mail_reply(self.orch, command)
            if reply is not None:
                return reply

            # Agent asked the user a question ("who should I send it to?"): the next message answers it.
            from core.agent import handle_pending_agent_reply
            reply = handle_pending_agent_reply(self.orch, command)
            if reply is not None:
                return reply

            # Coding-agent gate: Flexie asked who should build something (or what to build) and awaits the answer.
            from core.handlers.coding_agent import handle_contextual_query, handle_pending_reply
            reply = handle_pending_reply(self.orch, command)
            if reply is not None:
                return reply
            # "tell me the status" / "is it done?" / "fix that problem" while a coding agent is working or just finished
            reply = handle_contextual_query(self.orch, command)
            if reply is not None:
                return reply

            # 3D model just made or opened: "make the fins red", "make it bigger", "undo that" edit THAT model
            try:
                from core.features.model3d import handle_contextual as _model3d_followup
                reply = _model3d_followup(self.orch, command)
            except Exception as _e:  # noqa: BLE001
                self.logger.debug("3d follow-up check failed: %s", _e)
                reply = None
            if reply is not None:
                return reply

        # P0 Feature 10: Dictation Mode Bypass
        if self.dictation_active:
            if "stop dictation" in command.lower() or "end dictation" in command.lower():
                self.dictation_active = False
                self.orch.speak("Dictation mode ended.")
                return
            else:
                # Formatting commands
                cmd_l = command.lower()
                if cmd_l in ["new line", "newline"]:
                    pyautogui.press('enter')
                elif cmd_l == "comma":
                    pyautogui.write(", ")
                elif cmd_l in ["full stop", "period"]:
                    pyautogui.write(". ")
                elif cmd_l == "new paragraph":
                    pyautogui.press(['enter', 'enter'])
                else:
                    pyautogui.write(command + " ")
                return

        # Handle Dictation Trigger
        if "start dictation" in command.lower() or "dictation mode" in command.lower():
            self.dictation_active = True
            self.orch.speak("Dictation mode started. I will type whatever you say into the active window.")
            return

        # P0 Feature 9: Meeting Mode
        if "start meeting mode" in command.lower():
            self.meeting_active = True
            self.orch.speak("Meeting mode activated. I am now transcribing the conversation and extracting action items. Say 'Stop meeting mode' to finish.")
            return

        if self.meeting_active:
            if "stop meeting mode" in command.lower() or "end meeting mode" in command.lower():
                self.meeting_active = False
                self.orch.speak("Meeting ended. Generating summary and action items...")
                # Pseudo-logic to compile the transcript stored in memory
                context_getter = getattr(self.orch.memory, "get_conversation_messages", None)
                if callable(context_getter):
                    transcript = "\n".join(
                        f"{item.get('role', 'user')}: {item.get('content', '')}"
                        for item in context_getter(limit=20)
                    )
                elif getattr(self.orch, "memory", None) is None:
                    transcript = ""
                else:
                    transcript = self.orch.memory.get_context(limit=20)
                summary = self.orch.brain.ask(f"Summarize this meeting transcript and extract tasks:\n{transcript}")
                if self._save_meeting_summary(summary):
                    self.orch.speak("Meeting summary saved to your workspace.")
                else:
                    self.orch.speak("I couldn't save the meeting summary, but here it is: " + str(summary)[:300])
                return
            else:
                # Just log the transcript quietly
                try:
                    self.orch.memory.add("transcript", command)
                except Exception as e:  # noqa: BLE001
                    self.logger.debug("meeting transcript line not stored: %s", e)
                return

        # P0 Feature 6: Voice Notes
        if command.lower().startswith("take a note") or command.lower().startswith("remember this"):
            note = command.lower().replace("take a note", "").replace("remember this", "").strip()
            if not note:
                self.orch.speak("What should I note down?")
            else:
                vs = getattr(getattr(self.orch, "brain", None), "vector_store", None)
                try:
                    if vs is None:
                        raise RuntimeError("memory store is not running")
                    vs.add_episode(f"note_{time.time()}", f"User Note: {note}")
                    self.orch.speak("Note saved.")
                except Exception as e:  # noqa: BLE001
                    self.logger.warning("note not saved: %s", e)
                    self.orch.speak("I couldn't save that note because my memory store isn't available right now.")
            return

        # P0 Feature 7: Voice Memory Search
        if "what did we discuss" in command.lower() or "search memory" in command.lower() or "what did i save" in command.lower():
            self.orch.speak("Let me check my long-term memory...", silent=True)
            vs = getattr(getattr(self.orch, "brain", None), "vector_store", None)
            try:
                results = vs.search_episodes(command, limit=3) if vs is not None else None
            except Exception as e:  # noqa: BLE001
                self.logger.warning("memory search failed: %s", e)
                results = None
            if vs is None:
                self.orch.speak("My long-term memory isn't available right now, so I can't search it.")
                return
            if results:
                context = "\n".join([r.get('text', '') for r in results])
                response = self.orch.brain.ask(f"Based on these memory chunks:\n{context}\n\nAnswer the user: '{command}'")
                self.orch.speak(response)
            else:
                self.orch.speak("I couldn't find anything related to that in my memory.")
            return

        # P0 Feature 8: Personal Assistant Mode (Daily Briefing)
        if command.lower() in ["good morning flexie", "daily briefing", "system report"]:
            self.orch.speak(f"Good morning {Config.USER_NAME}! Gathering your daily briefing...", silent=True)
            # Gather state
            try:
                notes = self.orch.brain.vector_store.search_episodes("User Note", limit=3)
            except Exception as e:  # noqa: BLE001
                self.logger.debug("briefing notes unavailable: %s", e)
                notes = []
            notes_text = "Recent notes:\n" + "\n".join([n.get('text', '') for n in notes]) if notes else "No recent notes."

            prompt = (
                f"Generate a very brief spoken daily briefing for {Config.USER_NAME}.\n"
                f"Include:\n{notes_text}\n"
                "System status is GREEN. Mention the time and wish them a productive day."
            )
            briefing = self.orch.brain.ask(prompt)
            self.orch.speak(briefing)
            return

        # P0 Feature 5: Voice Macros
        if command.lower() in self.macros:
            self.orch.speak(f"Executing macro: {command}")
            from core.queue_item import tagged
            for step in self.macros[command.lower()]:
                self.orch.cmd_queue.put(tagged(step, "macro"))
            return

        command = self._smart_followup(command)

        # Thread safety delegation guard
        curr_thread = threading.get_ident()
        if curr_thread in getattr(self.orch, "_retired_threads", ()):
            self.logger.warning("Refused %r from a worker the watchdog retired (it hung earlier).", command)
            return "failed"
        if hasattr(self.orch, "_action_thread_id") and curr_thread != self.orch._action_thread_id:
            self.logger.info(f"[THREAD SAFE DELEGATION]: Queueing command '{command}' from thread {curr_thread}")
            from core.queue_item import tagged
            self.orch.cmd_queue.put(tagged(command, getattr(self, "_cmd_source", "user")))
            return "delegated"

        # 1. Start Telemetry Trace
        trace = self.telemetry.start_trace(command)

        # 2. Safety Validation
        if not self.safety.validate(command):
            self.orch.speak("Security Alert: This command violates safety protocols and has been blocked.")
            self.telemetry.end_trace(trace, status="blocked", error="Safety violation")
            return "blocked"

        # 3. DANGER GATE & PERMISSION CHECK: high-impact actions require explicit human confirmation.
        is_dangerous = self.danger_gate.detect(command)
        perm_level = self.permission_system.classify_action(command) if self.permission_system else None
        ps = self.permission_system
        needs_level = bool(
            perm_level and ps
            and perm_level.value >= PermissionLevel.USER_CONFIRMATION.value
            and ps.current_level.value < perm_level.value
        )
        # An approval that is currently active at/above the required level already covers
        # this command (e.g. the agent executor asked the user a moment ago) — don't ask twice.
        approval_active = bool(
            perm_level and ps
            and (
                (ps.current_level.value > ps.default_level.value
                 and ps.current_level.value >= perm_level.value)
                or ps.grant_covers(perm_level)   # approved a moment ago for THIS running action
            )
        )
        # The agent layer marks commands whose capability can't be undone or sends words to someone (core/agent/catalogue.py).
        forced = bool(getattr(self, "_force_confirm_next", False))
        self._force_confirm_next = False
        requires_approval = (is_dangerous or needs_level or forced) and not approval_active
        if requires_approval and not forced:
            try:                                          # "cancel shutdown" only stops one: always safe, never asks
                from core.handlers.system import power_action
                if power_action(command) == "cancel":
                    requires_approval = False
            except Exception:  # noqa: BLE001
                pass
        if requires_approval and not forced and self._only_drafts_mail(command):
            requires_approval = False                 # the draft step asks "send it?" with the full text read back
        # Remembered approvals (core/approval_store.py): "never allow this" always wins; "always allow this" only skips
        # the question for the same exact, non-protected action (never shutdown, delete, pay, send or deploy).
        remembered = self._remembered_decision(command)
        if remembered == "always_deny":
            self.orch.speak("You told me never to allow that, so I did not run it. "
                            "Say 'forget my approvals' if you want me to ask again.")
            self.telemetry.end_trace(trace, status="blocked", error="Remembered denial")
            return "blocked"
        if requires_approval and remembered == "always_allow" and not forced:
            return self._run_preapproved(command, perm_level, trace)
        if requires_approval and getattr(self, "_cmd_source", "user") in ("automation", "schedule", "macro", "retired"):
            self.logger.warning("Refused a %s command that needs approval: %r", self._cmd_source, command)
            self.telemetry.end_trace(trace, status="blocked", error="background command needs approval")
            return "blocked"
        if requires_approval and self.pending_confirmation and getattr(self, "_cmd_source", "user") != "user":
            self.orch.speak("I'm still waiting for your answer to the earlier question, so I didn't start another one.")
            self.telemetry.end_trace(trace, status="blocked", error="another confirmation is open")
            return "blocked"
        if requires_approval:
            self.pending_confirmation = command
            self.pending_since = time.monotonic()
            self._pending_handler_args = getattr(self, "_handler_args", ((), {}))
            self.pending_request_id = None
            if self.permission_system:
                level_to_req = perm_level or PermissionLevel.USER_CONFIRMATION
                req = self.permission_system.create_approval_request(command, level=level_to_req)
                self.pending_request_id = req.get("id")
            if hasattr(self.orch, "send_to_ui"):
                self.orch.send_to_ui("APPROVAL_REQUEST", json.dumps({"action": str(command), "id": self.pending_request_id}))
            if is_dangerous:
                self.orch.speak(
                    "That action is destructive or irreversible. Say 'confirm' to proceed, or 'cancel' to abort."
                )
            else:
                self.orch.speak(
                    "That will change something on your computer. Say 'confirm' to proceed, or 'cancel' to abort."
                )
            self.telemetry.end_trace(trace, status="awaiting_confirmation")
            return "awaiting_confirmation"

        return self._invoke(command, trace)

    def _handle_confirmation(self, command: str) -> str:
        """Resolves a pending high-impact command against the user's reply.

        Returns an execution status so callers (e.g. the blocking action worker)
        know whether the deferred command actually ran.
        """
        # "yes, always" / "no, never": answer the question AND remember the answer for this exact action
        # (core/approval_store.py). Checked first because danger_gate deliberately does not know the word "always".
        remember = self._remember_reply(command)
        if remember == "always_deny":
            pending = self.pending_confirmation
            self._clear_pending(reject=True)
            if hasattr(self.orch, "send_to_ui"):
                self.orch.send_to_ui("APPROVAL_RESOLVED", "rejected")
            ok = self._remember_rule(pending, "always_deny")
            self.orch.speak("Cancelled. I will not allow that again." if ok else "Cancelled. No action was taken.")
            return "cancelled"
        if remember == "always_allow":
            ok = self._remember_rule(self.pending_confirmation, "always_allow")
            if ok:
                self.orch.speak("Okay. I will remember that and not ask again for this exact action.", silent=True)
            else:
                self.orch.speak("I will run it this time, but I always ask before that kind of action.")
            return self._approve_pending()
        if self.danger_gate.is_confirmation(command):
            return self._approve_pending()
        elif self.danger_gate.is_cancellation(command):
            self._clear_pending(reject=True)
            if hasattr(self.orch, "send_to_ui"):
                self.orch.send_to_ui("APPROVAL_RESOLVED", "rejected")
            self.orch.speak("Cancelled. No action was taken.")
            return "cancelled"
        else:
            self.orch.speak("Say 'confirm' to proceed, or 'cancel' to abort.")
            return "awaiting_confirmation"

    # ------------------------------------------------------------------ remembered approvals
    def _approval_store(self):
        store = getattr(self, "approvals", None)
        if store is None:
            from core.approval_store import default_store
            store = default_store()
        return store

    def _remembered_decision(self, command: str):
        try:
            return self._approval_store().lookup(command)
        except Exception as e:  # noqa: BLE001 -- a broken store means "ask as usual"
            self.logger.warning("approval store lookup failed: %s", e)
            return None

    def _remember_rule(self, command, decision: str) -> bool:
        if not command:
            return False
        try:
            ok, reason = self._approval_store().set_rule(command, decision)
            if not ok:
                self.logger.info("Not remembering %s for %r: %s", decision, command, reason)
            return ok
        except Exception as e:  # noqa: BLE001
            self.logger.warning("approval store write failed: %s", e)
            return False

    @staticmethod
    def _remember_reply(command: str):
        try:
            from core.approval_store import parse_remember_reply
            return parse_remember_reply(command)
        except Exception:  # noqa: BLE001
            return None

    def _run_preapproved(self, command: str, perm_level, trace) -> str:
        """Run a command the user said to always allow, through the same one-shot grant as a spoken 'confirm'."""
        self.logger.info("Remembered approval: running %r without asking", command)
        ps = self.permission_system
        rid = None
        if ps:
            req = ps.create_approval_request(command, level=perm_level or PermissionLevel.USER_CONFIRMATION)
            rid = req.get("id")
            if not (rid and ps.approve_request(rid)):
                self.orch.speak("I could not approve that automatically, so I did not run it.")
                self.telemetry.end_trace(trace, status="blocked", error="Remembered approval failed")
                return "blocked"
        outcome = None
        try:
            if ps:
                with ps.grant_scope(rid):
                    outcome = self._invoke(command, trace)
            else:
                outcome = self._invoke(command, trace)
            return outcome
        finally:
            self._audit_approved(command, outcome, "remembered")   # actions run by an "always allow" are logged too
            if ps:
                ps.consume_approval()

    _DRAFT_INTENTS = frozenset({"mail_send", "mail_compose", "mail_reply", "mail_forward", "mail_draft"})

    def _only_drafts_mail(self, command: str) -> bool:
        """True when the command only stages an email draft (the send needs a separate, explicit "send it")."""
        low = (command or "").lower()
        if re.search(r"\b(?:delete|erase|wipe|remove|pay|buy|transfer|forward\s+(?:all|every))\b", low):
            return False
        try:
            intent, _conf, _a = self.orch._resolve_route(low)
        except Exception:  # noqa: BLE001
            return False
        if intent in self._DRAFT_INTENTS:
            return True
        return intent == "comm" and bool(re.search(r"\b(?:e-?mail|mail)\b", low)) and "whatsapp" not in low

    def list_approval_rules(self) -> list:
        """Remembered approvals, oldest first (for a future 'what have I approved' voice intent)."""
        return self._approval_store().list_rules()

    def clear_approval_rules(self, decision: str | None = None) -> int:
        """Forget remembered approvals (all, or only 'always_allow' / 'always_deny'). Returns how many were removed."""
        return self._approval_store().clear(decision)

    def _approve_pending(self) -> str:
        """Run the command the pending confirmation question was about (the user approved it)."""
        confirmed = self.pending_confirmation
        rid = self.pending_request_id
        self.pending_confirmation = None
        self.pending_request_id = None
        approved = True
        if self.permission_system:
            # Approve exactly the request this question was about (never "whatever is pending").
            approved = bool(rid) and self.permission_system.approve_request(rid)
        if not approved:
            self.orch.speak("That request expired, so I did not run it.")
            if hasattr(self.orch, "send_to_ui"):
                self.orch.send_to_ui("APPROVAL_RESOLVED", "expired")
            return "cancelled"
        if hasattr(self.orch, "send_to_ui"):
            self.orch.send_to_ui("APPROVAL_RESOLVED", "approved")
        self.orch.speak("Confirmed. Executing now.", silent=True)
        # Dispatch with a fresh trace; the approval is a grant for THIS command only, active
        # only while it runs, and dropped afterwards.
        outcome = "failed"
        try:
            self._handler_args = getattr(self, "_pending_handler_args", ((), {}))
            if self.permission_system:
                with self.permission_system.grant_scope(rid):
                    outcome = self._invoke(confirmed)
                    return outcome
            outcome = self._invoke(confirmed)
            return outcome
        finally:
            if self.permission_system:
                self.permission_system.consume_approval()
            self._audit_approved(confirmed, outcome)

    def _audit_approved(self, command, outcome, approval: str = "spoken") -> None:
        """Append the approved action to the hash-chained audit log (core/security/audit_log.py). Never raises."""
        try:
            from core.security import audit_log
            audit_log.record(audit_log.classify_action(command or ""), source=getattr(self, "_cmd_source", "user"),
                             result=outcome, detail=command, approval=approval)
        except Exception as e:  # noqa: BLE001
            self.logger.debug("audit record failed: %s", e)

    def _invoke(self, command: str, trace: dict = None) -> str:
        """Runs the wrapped orchestrator logic and records a telemetry trace."""
        trace = trace or self.telemetry.start_trace(command)
        try:
            h_args, h_kwargs = getattr(self, "_handler_args", ((), {}))
            result = self.original_handle(command, *h_args, **h_kwargs)
            if result is False:
                self.telemetry.end_trace(trace, status="failed", error="Handler returned failure")
                return "failed"

            self.telemetry.end_trace(trace, status="success")

            context_getter = getattr(self.orch.memory, "get_conversation_messages", None)
            if callable(context_getter):
                context_list = context_getter(limit=3)
                context_str = "\n".join(
                    f"{item.get('role', 'user')}: {item.get('content', '')}"
                    for item in context_list
                )
            elif getattr(self.orch, "memory", None) is None:
                context_str = ""                       # memory engine not running: nothing to learn from, but the command itself succeeded
            else:
                context_str = self.orch.memory.get_context(limit=3)
                if not isinstance(context_str, str):
                    context_str = "\n".join(str(item) for item in context_str)
            self.long_term.learn_from_history(context_str)
            return "executed"

        except Exception as e:
            self.logger.error(f"Controller Execution Error: {e}")
            self.telemetry.end_trace(trace, status="failed", error=str(e))
            self.orch.speak(f"I encountered a technical issue during execution: {e}")
            return "failed"
