"""3D modelling by voice: "make a 3d model of a mug", "create a red 3d sphere of radius 3", "open the 3d model".

    model3d_create  build a model and save it as OBJ (+ colours) and STL in Documents/Flexie 3D, then open it
    model3d_open    open the last model again (or the folder)
    model3d_list    list the saved models

How a request becomes a model (core/modeling3d.py does the geometry):
    0. a plain rocket request ("make a 3d rocket", "a realistic rocket"): the approved built-in rocket design
    1. a plain shape when that is all the request is ("a blue cylinder radius 2 height 6")
    2. anything else is designed by the AI from your words: it returns a JSON list of parts (never code), which is
       validated (known shapes, finite numbers, capped sizes and part count), built, MEASURED, and sent back once so
       the AI can fix orientation, gaps and missing parts (FLEXIE_3D_REVIEW=0 skips that check)
    3. only when no AI model answers: a built-in design (mug, table, chair, snowman, house, tree, rocket, car)
Models open in Flexie's own viewer (core/modeling3d_viewer.py: a self-contained WebGL page in the browser).
FLEXIE_3D_VIEWER=system uses the app Windows has for .obj instead; FLEXIE_3D_AUTO_OPEN=0 only saves.
"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time

from core import modeling3d as m3d
from core.feature_registry import register

logger = logging.getLogger("Flexie.Model3D")

_last: dict = {}
_state: dict = {}
_lock = threading.Lock()

_FILLER = re.compile(
    r"^.*?\b(?:make|create|build|design|generate|model|sculpt|draw)\b\s*(?:me\s+|us\s+)?(?:an?\s+|the\s+|some\s+)?"
    r"(?:simple\s+|quick\s+|basic\s+|new\s+)?(?:3\s*-?\s*d|three\s*-?\s*d(?:imensional)?)\s*(?:model|object|shape|mesh|"
    r"version|design)?\s*(?:of\s+|for\s+|showing\s+)?(?:an?\s+|the\s+)?", re.I)


def _subject(command: str) -> str:
    s = _FILLER.sub("", command or "").strip()
    if s == (command or "").strip():                                    # "a 3d mug" / "mug in 3d"
        s = re.sub(r"\b(?:in\s+)?(?:3\s*-?\s*d|three\s*-?\s*d(?:imensional)?)\b", "", s, flags=re.I)
        s = re.sub(r"^.*?\b(?:make|create|build|design|generate|sculpt|draw|model)\b\s*(?:me\s+)?(?:an?\s+|the\s+)?", "",
                   s, flags=re.I)
    s = re.sub(r"\b(?:and\s+)?(?:open|show|display)\s+it\b.*$", "", s, flags=re.I)
    return re.sub(r"\s+", " ", s).strip(" .,!?")


# A plain rocket request always gets the approved design (the one saved as rocket_2); "rocket launcher",
# "rocket ship toy", "a rocket with three boosters" and every other object are designed by the AI.
_DEFAULT_ROCKET = re.compile(r"^(?:an?\s+|the\s+)?(?:(?:realistic|real|space|launch|big|tall|white|simple|nice)\s+)*"
                             r"rockets?$", re.I)


def _template_for(subject: str) -> dict | None:
    words = re.findall(r"[a-z]+", subject.lower())
    if not words or len(words) > 4:                                    # a long description deserves the model
        return None
    for name in m3d.TEMPLATES:
        if name in words or name + "s" in words:
            return m3d.template(name)
    return None


def _ask_spec(brain, prompt: str) -> dict | None:
    """One model call that must return a buildable spec (validated); None when it doesn't."""
    def ok(text: str) -> bool:
        try:
            m3d.validate_spec(_parse(text))
            return True
        except Exception:  # noqa: BLE001
            return False
    try:
        reply = brain.ask(prompt, use_rag=False, max_tokens=6000, expect_json=True, validate=ok)
    except TypeError:                                                  # older brain without expect_json / validate
        reply = brain.ask(prompt, use_rag=False, max_tokens=6000)
    except Exception as e:  # noqa: BLE001
        logger.info("3d: model request failed: %s", e)
        return None
    try:
        from core.llm_failure import is_failure_text
        if is_failure_text(reply):
            return None
        return m3d.validate_spec(_parse(reply))
    except Exception as e:  # noqa: BLE001
        logger.info("3d: model reply was not a valid spec: %s", e)
        return None


def _ai_spec(orch, subject: str) -> dict | None:
    """Design with the AI, then let it check the measured result once and correct it (orientation, gaps, parts)."""
    brain = getattr(orch, "brain", None)
    if brain is None or not subject:
        return None
    spec = _ask_spec(brain, m3d.SPEC_PROMPT + subject)
    if spec is None:                                                   # one retry: replies vary, providers blip
        spec = _ask_spec(brain, m3d.SPEC_PROMPT + subject)
    if spec is None:
        _state["ai_failed"] = True
        return None
    spec["name"] = spec.get("name") or subject[:40]
    if os.environ.get("FLEXIE_3D_REVIEW", "1") != "0":
        try:
            fixed = _ask_spec(brain, m3d.REVIEW_PROMPT.format(
                subject=subject, report=m3d.report(spec), spec=json.dumps(spec, separators=(",", ":"))))
            if fixed is not None and len(fixed["parts"]) >= max(2, len(spec["parts"]) // 2):
                fixed["name"] = fixed.get("name") or spec["name"]
                spec = fixed
        except Exception as e:  # noqa: BLE001   the first design still stands
            logger.info("3d: review pass skipped: %s", e)
    return spec


def _parse(text: str):
    return m3d.parse_json(text)                                    # repairs small-model JSON mistakes


def has_viewer(ext: str = ".obj") -> bool:
    """True when Windows has an app registered for ``ext`` (3D Viewer, Blender, a slicer ...)."""
    try:
        import winreg
    except ImportError:
        return False
    keys = [(winreg.HKEY_CURRENT_USER, rf"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\{ext}\UserChoice", "ProgId"),
            (winreg.HKEY_CLASSES_ROOT, ext, "")]
    for root, sub, value in keys:
        try:
            with winreg.OpenKey(root, sub) as k:
                if str(winreg.QueryValueEx(k, value)[0]).strip():
                    return True
        except OSError:
            pass
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, ext + r"\OpenWithProgids") as k:
            return winreg.QueryInfoKey(k)[1] > 0
    except OSError:
        return False


def _viewer_mode() -> str:
    """flexie (default): Flexie's own browser viewer. system: the app Windows has for .obj (3D Viewer, Blender)."""
    return "system" if os.environ.get("FLEXIE_3D_VIEWER", "flexie").strip().lower() == "system" else "flexie"


_viewer_tab = {"opened": 0.0, "folder": ""}
_REUSE_TAB_SECONDS = 2 * 3600


def _open(path: str, new_tab: bool = False) -> str:
    """'flexie' (Flexie's viewer in a new tab), 'reused' (the open viewer tab switched to it), 'viewer' (a 3D app),
    'folder' (Explorer, file selected) or ''. ``new_tab``: the user asked to open it, so always open a tab."""
    if os.environ.get("FLEXIE_3D_AUTO_OPEN", "1") == "0":
        return ""
    try:
        if _viewer_mode() == "flexie":
            html = os.path.splitext(path)[0] + ".html"
            if not os.path.isfile(html):
                from core.modeling3d_viewer import viewer_from_obj
                html = viewer_from_obj(path)
            import time as _time
            import webbrowser
            from pathlib import Path

            from core.modeling3d_viewer import publish_live
            folder = os.path.dirname(os.path.abspath(html))
            try:
                publish_live(html)                     # an open viewer tab follows to this model / edit
            except OSError as e:
                logger.info("3d: could not update the live viewer file: %s", e)
            recent = (_time.time() - _viewer_tab["opened"] < _REUSE_TAB_SECONDS and _viewer_tab["folder"] == folder)
            if recent and not new_tab and os.environ.get("FLEXIE_3D_REUSE_TAB", "1") != "0":
                return "reused"
            if webbrowser.open(Path(html).resolve().as_uri()):
                _viewer_tab.update(opened=_time.time(), folder=folder)
                return "flexie"
        if has_viewer(os.path.splitext(path)[1]):
            os.startfile(path)                                         # 3D Viewer / Blender / a slicer
            return "viewer"
        import subprocess
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])   # no "how do you want to open" prompt
        return "folder"
    except Exception as e:  # noqa: BLE001
        logger.info("3d: could not open %s: %s", path, e)
        return ""


_NO_VIEWER = " I opened its folder. The STL file is the one to send to a slicer for printing."


def _opened_note(how: str) -> str:
    if how == "flexie":
        return " Opening it in my 3D viewer: drag to rotate, scroll to zoom."
    if how == "reused":
        return " It's showing in your open 3D viewer tab (say 'open the 3D model' if you closed it)."
    return " Opening it now." if how == "viewer" else _NO_VIEWER if how == "folder" else ""


def _where(path: str) -> str:
    folder = os.path.dirname(path)
    docs = os.path.join(os.path.expanduser("~"), "Documents")
    if os.path.normcase(os.path.dirname(folder)) == os.path.normcase(docs):
        return f"your Documents, in the {os.path.basename(folder)} folder"
    return os.path.basename(folder) or folder


def _describe(res: dict, how: str) -> str:
    w, h, d = res["size"]
    return (f"Made a 3D {res['name']} from {res['parts']} part{'s' if res['parts'] != 1 else ''} ({how}), about "
            f"{w:g} by {h:g} by {d:g} units. Saved as {os.path.basename(res['obj'])} and "
            f"{os.path.basename(res['stl'])} in {_where(res['obj'])}.")


_SHAPE_FIRST = re.compile(r"^(?:(?:small|big|large|tiny|simple|plain|solid)\s+)?(?:\w+\s+)?(?:"
                          + "|".join(list(m3d.SHAPES) + list(m3d._SHAPE_ALIASES)) + r")s?\b", re.I)


def handle_create(orch, command: str) -> bool:
    subject = _subject(command)
    spec, how = None, ""
    _state.clear()
    if _DEFAULT_ROCKET.match(subject):                                 # the user's chosen rocket ("rocket 2")
        spec, how = m3d.template("rocket"), "your default rocket design"
    elif _SHAPE_FIRST.match(subject):                                  # "red sphere of radius 3": exact, no AI needed
        spec, how = m3d.primitive_from_text(subject), "basic shape"
    if spec is None and subject and getattr(orch, "brain", None) is not None:
        orch.speak(f"Designing a 3D {subject}. Give me a moment, I'll check it once it's built.")
        spec, how = _ai_spec(orch, subject), "designed by AI"
    if spec is None:                                                   # offline: no AI answered
        why = "the AI's design didn't pass my checks" if _state.get("ai_failed") else "no AI model answered"
        spec, how = _template_for(subject), f"built-in design, as {why}"
    if spec is None:
        spec, how = m3d.primitive_from_text(subject or command), "basic shape"
    if spec is None:
        why = "the AI's design didn't pass my checks twice" if _state.get("ai_failed") else "no AI model answered"
        orch.speak(f"I couldn't design that one: {why}. Please try again; without an AI I can "
                   "always make " + ", ".join(n for n in m3d.TEMPLATES if n != "cup")
                   + ", or a shape like 'a red 3d sphere of radius 3'.")
        return True
    try:
        spec = m3d.ground(m3d.tidy(m3d.validate_spec(spec)))          # wheels upright fixed; rests on the floor
        res = m3d.export(spec)
    except m3d.SpecError as e:
        orch.speak(f"I couldn't build that model: {e}.")
        return True
    try:
        from core.modeling3d_viewer import write_viewer
        res["html"] = write_viewer(spec, res)
    except Exception as e:  # noqa: BLE001   the model files are already saved; the viewer is a bonus
        logger.warning("3d: viewer page failed: %s", e)
    save_design(res, spec, history=[])
    _focus(res)
    orch.speak(_describe(res, how) + _opened_note(_open(res["obj"]))
               + " Tell me what to change, like 'make the fins red' or 'make it bigger'.")
    try:
        orch.send_to_ui("SAY", f"3D model saved:\n{res['obj']}\n{res['stl']} (for 3D printing)"
                               + (f"\nViewer: {res['html']}" if res.get("html") else ""))
    except Exception:  # noqa: BLE001
        pass
    from core import ui_events
    ui_events.card(orch, "model3d", f"3D model: {os.path.splitext(os.path.basename(res['obj']))[0]}",
                   f"{len(spec.get('parts', []))} parts ({how}). Saved in {os.path.dirname(res['obj'])}", icon="🧊",
                   actions=[{"label": "Open viewer", "open": res.get("html") or res["obj"]},
                            {"label": "Open folder", "open": os.path.dirname(res["obj"])},
                            {"label": "Make it bigger", "cmd": "make it bigger"}])
    return True


def _named_model(command: str) -> str | None:
    """'open the 3d rocket model' -> the newest saved model whose name appears in the request."""
    folder = m3d.output_dir()
    low = " " + re.sub(r"[^a-z0-9]+", " ", (command or "").lower()) + " "
    hits = []
    for f in os.listdir(folder):
        if f.endswith(".obj"):
            words = re.sub(r"[^a-z0-9]+", " ", f[:-4].lower()).strip()
            if words and f" {words} " in low:
                hits.append(os.path.join(folder, f))
    return max(hits, key=os.path.getmtime) if hits else None


def handle_open(orch, command: str) -> bool:
    named = _named_model(command)
    if named:
        name = os.path.splitext(os.path.basename(named))[0].replace("_", " ")
        _focus({"obj": named, "name": name})
        how = _open(named, new_tab=True)
        orch.speak(f"Opening your 3D {name}." if how in ("viewer", "flexie") else
                   f"Your 3D {name} is in {_where(named)}." + _opened_note(how))
        return True
    with _lock:
        last = dict(_last)
    if last and os.path.isfile(last.get("obj", "")):
        _focus(last)
        how = _open(last["obj"], new_tab=True)
        orch.speak(f"Opening your 3D {last['name']}." if how in ("viewer", "flexie") else
                   f"Your 3D {last['name']} is in {_where(last['obj'])}." + _opened_note(how))
        return True
    folder = m3d.output_dir()
    files = sorted((f for f in os.listdir(folder) if f.endswith(".obj")),
                   key=lambda f: os.path.getmtime(os.path.join(folder, f)), reverse=True)
    if not files:
        orch.speak("You don't have any 3D models yet. Try 'make a 3d model of a mug'.")
        return True
    path = os.path.join(folder, files[0])
    _focus({"obj": path, "name": files[0][:-4].replace("_", " ")})
    how = _open(path, new_tab=True)
    orch.speak(f"Opening {files[0][:-4]}." if how in ("viewer", "flexie") else f"Your latest model is {files[0]}." + _opened_note(how))
    return True


def handle_list(orch, command: str) -> bool:
    folder = m3d.output_dir()
    files = sorted((f[:-4] for f in os.listdir(folder) if f.endswith(".obj")),
                   key=lambda n: os.path.getmtime(os.path.join(folder, n + ".obj")), reverse=True)
    if not files:
        orch.speak("You don't have any 3D models yet. Try 'make a 3d model of a mug'.")
    else:
        orch.speak(f"You have {len(files)} 3D model{'s' if len(files) != 1 else ''}: " + ", ".join(files[:10])
                   + f". They're in {_where(os.path.join(folder, 'x'))}.")
    return True


# ------------------------------------------------------------------------------------------------ editing
EDIT_WINDOW = 15 * 60          # seconds after creating / opening / editing a model in which follow-ups edit it
HISTORY = 5                    # earlier versions kept for "undo"


def _focus(res: dict) -> None:
    with _lock:
        keep = {k: res[k] for k in ("obj", "stl", "html", "name") if k in res}
        _last.clear()
        _last.update(keep, at=time.time())


def _design_path(obj_path: str) -> str:
    return os.path.splitext(obj_path)[0] + ".json"


def save_design(res: dict, spec: dict, history: list) -> None:
    """<model>.json beside the files: the design (so it can be edited) and a few earlier versions (for undo)."""
    try:
        with open(_design_path(res["obj"]), "w", encoding="utf-8") as fh:
            json.dump({"spec": spec, "history": history[-HISTORY:]}, fh, separators=(",", ":"))
    except OSError as e:
        logger.warning("3d: could not save the design: %s", e)


def load_design(obj_path: str):
    """(spec, history) for a saved model, or (None, []) when it has no design file and isn't a built-in design."""
    try:
        with open(_design_path(obj_path), encoding="utf-8") as fh:
            data = json.load(fh)
        return m3d.validate_spec(data["spec"]), [h for h in data.get("history", []) if isinstance(h, dict)]
    except (OSError, ValueError, KeyError, m3d.SpecError):
        pass
    stem = re.sub(r"_\d+$", "", os.path.splitext(os.path.basename(obj_path))[0])   # rocket_2 -> rocket
    t = m3d.template(stem)
    return (m3d.ground(m3d.validate_spec(t)), []) if t else (None, [])


def _target(command: str):
    named = _named_model(command)
    if named:
        return named
    with _lock:
        return _last.get("obj")


def _rebuild(orch, obj_path: str, spec: dict, history: list, summary: str) -> None:
    spec = m3d.ground(m3d.validate_spec(spec))
    res = m3d.export(spec, folder=os.path.dirname(obj_path), base=os.path.splitext(obj_path)[0])
    try:
        from core.modeling3d_viewer import write_viewer
        res["html"] = write_viewer(spec, res)
    except Exception as e:  # noqa: BLE001
        logger.warning("3d: viewer page failed: %s", e)
    save_design(res, spec, history)
    _focus(res)
    how = _open(res["obj"])
    orch.speak(summary + (" Here it is." if how in ("flexie", "viewer") else ""))


_RULES_END = "STEPS ("


def handle_edit(orch, command: str) -> bool:
    obj = _target(command)
    if not obj or not os.path.isfile(obj):
        orch.speak("Which model? Make one first, or say 'open the 3d rocket' and then tell me what to change.")
        return True
    spec, history = load_design(obj)
    name = os.path.splitext(os.path.basename(obj))[0].replace("_", " ")
    if spec is None:
        orch.speak(f"I can't edit the {name}: it was made before I kept designs. Ask me to make it again and then edit it.")
        return True
    from core.model3d_edit import EDIT_PROMPT, apply_edit
    simple = apply_edit(spec, command)
    if simple is not None:
        new, summary = simple
        if new == spec:
            orch.speak(summary)
            return True
        _rebuild(orch, obj, new, history + [spec], summary)
        return True
    brain = getattr(orch, "brain", None)
    if brain is None:
        orch.speak("That change needs an AI model and none is available. I can still change colours, size, or remove "
                   "parts, like 'make the fins red' or 'make it bigger'.")
        return True
    orch.speak(f"Changing the {name}. One moment.")
    rules = m3d.SPEC_PROMPT.split(_RULES_END)[0]
    new = _ask_spec(brain, EDIT_PROMPT.format(rules=rules, change=command, spec=json.dumps(spec, separators=(",", ":"))))
    if new is None:
        orch.speak("I couldn't make that change: the AI's version didn't pass my checks, so the model is unchanged.")
        return True
    new["name"] = spec["name"]
    _rebuild(orch, obj, new, history + [spec], f"Done: {command.strip().rstrip('.')}.")
    return True


def handle_undo(orch, command: str) -> bool:
    obj = _target(command)
    spec, history = load_design(obj) if obj and os.path.isfile(obj) else (None, [])
    if not history:
        orch.speak("There's no earlier version of that model to go back to.")
        return True
    _rebuild(orch, obj, history[-1], history[:-1], "Undone: back to the previous version.")
    return True


_EDIT_VERB = re.compile(
    r"^\s*(?:hey\s+|ok\s+)?(?:flexi(?:e|ee)?\W*\s*)?(?:please\s+|can\s+you\s+|could\s+you\s+|now\s+|also\s+|and\s+)*"
    r"(?:change|make|turn|paint|colou?r|recolou?r|set|resize|scale|enlarge|shrink|grow|remove|delete|drop|hide|"
    r"take\s+(?:off|away|out)|add|put|give|move|rotate|tilt|replace|swap|switch|undo|revert|go\s+back)\b", re.I)
_NOT_3D = re.compile(
    r"\b(?:file|folder|document|doc|pdf|mail|email|message|whatsapp|volume|louder|quieter|brightness|brighter|dimmer|"
    r"screen|wallpaper|theme|tab|app|song|music|video|youtube|alarm|reminder|note|password|timer|calendar|"
    r"meeting|event|font|text|voice|speech|mode|playlist|desktop|browser|chrome|setting|system|computer|pc|laptop|"
    r"phone|light|lights)\b|\b(?:3\s*-?\s*d\s+model\s+of|make\s+(?:me\s+)?an?\s+(?:new\s+)?3\s*-?\s*d)\b"
    r"|\b(?:close|minimi[sz]e|maximi[sz]e|snap|switch|focus|move)\s+(?:the\s+|this\s+|that\s+)?(?:\w+\s+)?windows?\b", re.I)


def handle_contextual(orch, command: str):
    """Called by the controller before routing: right after a model was made or opened, 'make the fins red' edits
    it. Returns 'executed', or None to let normal routing handle the command."""
    with _lock:
        at, obj = _last.get("at", 0.0), _last.get("obj")
    if not obj or time.time() - at > EDIT_WINDOW or not os.path.isfile(obj):
        return None
    text = (command or "").strip()
    if not _EDIT_VERB.match(text) or _NOT_3D.search(text):
        return None
    if re.match(r"^\s*(?:undo|revert|go\s+back)\b", text, re.I):
        handle_undo(orch, text)
    else:
        handle_edit(orch, text)
    return "executed"


# ------------------------------------------------------------------------------------------------ molecules
_MOL_WORDS = r"(?:molecule|molecular\s+(?:structure|model)|chemical\s+structure|structure|compound|chemical)"


def _molecule_subject(command: str) -> str:
    t = re.sub(r"\s+", " ", (command or "").strip()).strip(" .?!")
    m = re.search(rf"\b{_MOL_WORDS}\s+(?:of|for)\s+(?:an?\s+|the\s+)?(.+)$", t, re.I)
    if m:
        s = m.group(1)
    else:                                                              # "a caffeine molecule", "aspirin in 3d"
        m = re.search(rf"(?:\b(?:make|create|build|show|draw|generate|render|display|model)\b\s+(?:me\s+)?)?"
                      rf"(?:an?\s+|the\s+)?(?:3\s*-?\s*d\s+)?(.+?)\s+{_MOL_WORDS}\b", t, re.I)
        s = m.group(1) if m else t
    s = re.sub(r"\b(?:in\s+)?3\s*-?\s*d\b|\b(?:and\s+)?(?:open|show)\s+it\b.*$", "", s, flags=re.I)
    return s.strip(" .,'\"")


def handle_molecule(orch, command: str) -> bool:
    from core import molecule3d as mol3d
    subject = _molecule_subject(command)
    if not subject:
        orch.speak("Which molecule? For example, 'create a 3d molecule of caffeine'.")
        return True
    orch.speak(f"Getting the real 3D structure of {subject}.")
    try:
        spec, how = mol3d.build(subject, getattr(orch, "brain", None))
    except mol3d.MoleculeError as e:
        orch.speak(f"I couldn't build that molecule: {e}.")
        return True
    summary = spec.pop("_summary")
    try:
        spec = m3d.ground(m3d.validate_spec(spec))
        res = m3d.export(spec)
        from core.modeling3d_viewer import write_viewer
        res["html"] = write_viewer(spec, res)
    except Exception as e:  # noqa: BLE001
        orch.speak(f"I couldn't build that molecule: {e}.")
        return True
    save_design(res, spec, history=[])
    _focus(res)
    orch.speak(f"Here's {subject}, {mol3d.describe(summary)} ({how})." + _opened_note(_open(res["obj"]))
               + " Every atom is labelled; the key shows which colour is which element.")
    return True


_3D = r"(?:3\s*-?\s*d|three\s*-?\s*d(?:imensional)?)"
register(
    "model3d_molecule", handle_molecule,
    patterns=[(r"\b(?:make|create|build|show|draw|generate|render|display|model|design)\b.{0,40}?\b(?:molecule|molecular\s+"
               r"(?:structure|model)|chemical\s+structure)\b", 0.98),
              (r"\b" + _3D + r"\s+(?:molecule|molecular\s+structure|chemical\s+structure|structure)\s+of\b", 0.98),
              (r"\b(?:molecule|molecular\s+structure|chemical\s+structure)\s+of\s+\w+.{0,20}\b" + _3D + r"\b", 0.98)],
    summary="show a real molecule in 3D (atoms labelled, bonds, formula) from its name or SMILES, using PubChem / RDKit",
    effect="write", online=True, example="create a 3d molecule of caffeine")

register(
    "model3d_create", handle_create,
    patterns=[
        (r"\b(?:make|create|build|design|generate|sculpt|draw)\b.{0,40}?\b" + _3D + r"\b(?!\s+(?:viewer|printer|paint)\b)", 0.97),
        (r"\b" + _3D + r"\s+model\s+of\b", 0.97),
        (r"\bmodel\s+(?:an?\s+|the\s+)?\w+(?:\s+\w+)?\s+in\s+" + _3D + r"\b", 0.96),
    ],
    summary="make a 3D model (OBJ with colours + STL for printing) from a description, a built-in design or a shape",
    effect="write", online=False, example="make a 3d model of a mug")

register(
    "model3d_open", handle_open,
    patterns=[(r"^\s*(?:please\s+)?(?:open|show|view|display)\s+(?:me\s+)?(?:the\s+|my\s+|that\s+|last\s+|latest\s+)*"
               + _3D + r"\s+(?:model|object|file|design)\b", 0.97),
              (r"^\s*(?:please\s+)?(?:open|show|view|display)\s+(?:me\s+)?(?:the\s+|my\s+|that\s+|last\s+|latest\s+)*"
               + _3D + r"\s+(?!(?:viewer|builder|paint|printer|print|max|studio|app)\b)[a-z][\w ]{0,40}$", 0.96)],
    summary="open the last 3D model Flexie made", effect="read", online=False, example="open the 3d model")

register(
    "model3d_list", handle_list,
    patterns=[(r"\b(?:list|show|what\s+are)\s+(?:all\s+)?(?:my\s+)?" + _3D + r"\s+models\b", 0.97)],
    summary="list the 3D models Flexie has made", effect="read", online=False, example="list my 3d models")

register(
    "model3d_edit", handle_edit,
    patterns=[(r"^\s*(?:please\s+)?(?:edit|change|modify|update|recolou?r|paint|make)\s+(?:the\s+|my\s+|that\s+)?"
               + _3D + r"\s+(?!model\s+of\b)\w+", 0.96),
              (r"\b(?:edit|change|modify|update)\s+(?:the\s+|my\s+|that\s+)?(?:last\s+)?" + _3D + r"\s+model\b", 0.97)],
    summary="change a 3D model Flexie made: colours, size, remove or add parts (edits the same model, keeps undo)",
    effect="write", online=False, example="change the 3d rocket fins to red")

register(
    "model3d_undo", handle_undo,
    patterns=[(r"^\s*(?:please\s+)?(?:undo|revert)\s+(?:the\s+|my\s+|that\s+)?(?:last\s+)?(?:" + _3D
               + r"\s+(?:model\s+)?(?:change|edit)|change\s+to\s+the\s+" + _3D + r"\s+model)\b", 0.97)],
    summary="undo the last change to a 3D model", effect="write", online=False, example="undo the last 3d change")
