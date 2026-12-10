"""Voice intent "doctor": "run diagnostics", "health check", "check yourself", "are you working properly"."""
import json
import logging


def handle_doctor(orch, c):
    send = getattr(orch, "send_to_ui", None)
    if callable(send):
        send("STATE", "PROCESSING")
    try:
        from core.doctor import run_checks, summary_text
        checks = run_checks()
        text = summary_text(checks)
    except Exception as e:  # noqa: BLE001
        logging.getLogger("Flexie.Doctor").exception("doctor failed: %s", e)
        orch.speak("I couldn't finish the health check. Run python -m core.doctor in a terminal for details.")
        return True
    if callable(send):
        try:
            bad = [c for c in checks if c.status != "ok"]
            send("NOTIFY", json.dumps({
                "title": "Health check",
                "msg": "\n".join(f"{c.status.upper()} {c.name}: {c.detail}" for c in bad) or text,
                "type": "error" if any(c.status == "fail" for c in bad) else ("warning" if bad else "info"),
                "duration": 8000,
            }))
        except Exception:  # noqa: BLE001
            pass
    orch.speak(text)
    return True
