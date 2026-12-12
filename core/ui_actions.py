"""Things the popup and orb ask Flexie to do directly (not by typing a sentence).

* a file dropped on the orb: summarise / explain / search inside / read text / open
* a snipped part of the screen plus a question
* forgetting one item of "what Flexie has in mind" (a context chip's ✕)

Everything runs on a background thread and answers through orch.speak, so it shows in the popup like any reply.
"""
from __future__ import annotations

import logging
import os
import threading

logger = logging.getLogger(__name__)

TEXT_EXT = {".txt", ".md", ".csv", ".log", ".json", ".xml", ".yaml", ".yml", ".ini", ".cfg", ".toml", ".html", ".htm",
            ".css", ".rst"}
CODE_EXT = {".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".c", ".cpp", ".h", ".cs", ".go", ".rs", ".rb", ".php",
            ".kt", ".swift", ".sql", ".sh", ".ps1", ".bat", ".lua", ".dart"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".tif", ".tiff"}
DOC_EXT = {".pdf", ".docx"}
MODEL_EXT = {".obj"}          # what Flexie's own 3D viewer can load
MAX_CHARS = 12000          # what we send to the model: enough for a summary, small enough for free tiers
MAX_BYTES = 25 * 1024 * 1024


def actions_for(path: str) -> list[tuple[str, str]]:
    """(action id, menu label) pairs offered for a dropped file. Pure: the orb's menu and the tests use it."""
    if os.path.isdir(path):
        return [("open", "Open folder"), ("summarize", "What's in this folder?")]
    ext = os.path.splitext(path)[1].lower()
    acts: list[tuple[str, str]] = []
    if ext in CODE_EXT:
        acts += [("explain", "Explain this code"), ("summarize", "Summarise it"), ("search", "Search inside…")]
    elif ext in TEXT_EXT or ext in DOC_EXT:
        acts += [("summarize", "Summarise it"), ("search", "Search inside…")]
    elif ext in IMAGE_EXT:
        acts += [("ocr", "Read the text in it"), ("summarize", "Explain what the text says")]
    elif ext in MODEL_EXT:
        acts.append(("view3d", "Show it in the 3D viewer"))
    acts.append(("open", "Open it"))
    return acts


def read_text(path: str, limit: int = MAX_CHARS) -> str:
    """Plain text of a text, code, PDF, Word or image file (images via OCR). '' when nothing readable."""
    ext = os.path.splitext(path)[1].lower()
    try:
        if os.path.getsize(path) > MAX_BYTES:
            return ""
        if ext == ".pdf":
            import fitz  # PyMuPDF
            out = []
            with fitz.open(path) as doc:
                for page in doc:
                    out.append(page.get_text())
                    if sum(map(len, out)) > limit:
                        break
            return "".join(out)[:limit]
        if ext == ".docx":
            import re
            import zipfile
            with zipfile.ZipFile(path) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            xml = re.sub(r"</w:p>", "\n", xml)
            return re.sub(r"<[^>]+>", "", xml)[:limit]
        if ext in IMAGE_EXT:
            return ocr_image(path)[:limit]
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except Exception as e:  # noqa: BLE001
        logger.info("read_text(%s) failed: %s", os.path.basename(path), e)
        return ""


def ocr_image(path: str) -> str:
    try:
        import pytesseract
        from PIL import Image

        from utils.config import Config
        cmd = getattr(Config, "TESSERACT_PATH", "")
        if cmd and os.path.exists(cmd):
            pytesseract.pytesseract.tesseract_cmd = cmd
        with Image.open(path) as im:
            return pytesseract.image_to_string(im).strip()
    except (Exception, SystemExit) as e:  # noqa: BLE001 - pytesseract raises SystemExit on a broken Tesseract
        logger.info("OCR failed: %s", e)
        return ""


def _folder_listing(path: str) -> str:
    try:
        names = sorted(os.listdir(path))
    except OSError:
        return ""
    dirs = [n + "/" for n in names if os.path.isdir(os.path.join(path, n))]
    files = [n for n in names if not os.path.isdir(os.path.join(path, n))]
    return "\n".join((dirs + files)[:200])


def _ask(orch, prompt: str) -> str:
    try:
        return (orch.brain.ask(prompt, use_rag=False, max_tokens=700) or "").strip()
    except Exception as e:  # noqa: BLE001
        logger.warning("ui action LLM call failed: %s", e)
        return ""


def _say(orch, text: str):
    orch.speak(text)


def run_file_action(orch, path: str, action: str, query: str = "") -> None:
    threading.Thread(target=_file_action, args=(orch, path, action, query), daemon=True,
                     name="flexie-file-action").start()


def _file_action(orch, path: str, action: str, query: str = "") -> None:
    path = os.path.abspath(str(path or ""))
    name = os.path.basename(path.rstrip("\\/")) or path
    if not os.path.exists(path):
        _say(orch, f"I can't find {name} any more.")
        return
    try:
        orch.ctx.refs.push("folder" if os.path.isdir(path) else "file", path)
    except Exception:  # noqa: BLE001
        pass
    if action == "open":
        try:
            os.startfile(path)
            _say(orch, f"Opened {name}.")
        except OSError as e:
            _say(orch, f"I couldn't open {name}: {e}")
        return
    if action == "view3d":
        try:
            from core.modeling3d_viewer import viewer_from_obj
            os.startfile(viewer_from_obj(path))
            _say(orch, f"Showing {name} in the 3D viewer.")
        except Exception as e:  # noqa: BLE001
            _say(orch, f"I couldn't show {name} in 3D: {str(e)[:120]}")
        return
    if os.path.isdir(path):
        listing = _folder_listing(path)
        if not listing:
            _say(orch, f"{name} is empty.")
            return
        answer = _ask(orch, f"Here is the list of what is inside the folder '{name}':\n{listing}\n\n"
                            "In 3 to 5 short sentences, say what this folder seems to be and what the main things in it are.")
        _say(orch, answer or f"{name} holds {len(listing.splitlines())} items.")
        return
    text = read_text(path)
    if not text.strip():
        _say(orch, f"I couldn't read any text in {name}." + (" The picture may have no clear text." if
                                                              os.path.splitext(path)[1].lower() in IMAGE_EXT else ""))
        return
    if action == "ocr":
        orch.send_to_ui("SAY", f"**Text in {name}:**\n\n{text[:4000]}")
        _say(orch, f"I read {len(text.split())} words from {name}; they're on your screen.")
        return
    if action == "search":
        q = (query or "").strip()
        if not q:
            _say(orch, "What should I look for inside it?")
            return
        hits = [ln.strip() for ln in text.splitlines() if q.lower() in ln.lower()][:8]
        if hits:
            orch.send_to_ui("SAY", f"**'{q}' in {name}** ({len(hits)} line{'s' if len(hits) != 1 else ''} shown):\n\n"
                                   + "\n".join(f"- {h[:200]}" for h in hits))
            _say(orch, f"Found '{q}' {len(hits)} time{'s' if len(hits) != 1 else ''} in {name}.")
            return
        answer = _ask(orch, f"Document '{name}':\n{text}\n\nQuestion: {q}\nAnswer only from the document, briefly. "
                            "If the document does not say, reply exactly: Not in the document.")
        _say(orch, answer or f"I couldn't find '{q}' in {name}.")
        return
    if action == "explain":
        prompt = (f"Explain this code file '{name}' to a developer in plain words: what it does, the main parts, "
                  f"and anything that looks wrong. Be brief.\n\n```\n{text}\n```")
    else:
        prompt = f"Summarise '{name}' in 4 to 6 short bullet points.\n\n{text}"
    answer = _ask(orch, prompt)
    _say(orch, answer or f"I couldn't get a summary of {name} right now. The AI services may be busy; try again soon.")


def run_snip_question(orch, image_path: str, question: str) -> None:
    threading.Thread(target=_snip, args=(orch, image_path, question), daemon=True, name="flexie-snip").start()


def _snip(orch, image_path: str, question: str) -> None:
    if not os.path.isfile(image_path):
        _say(orch, "The snip was lost before I could read it. Please try again.")
        return
    question = (question or "").strip() or "Explain what this shows."
    text = ocr_image(image_path)
    try:
        from core import ui_events
        ui_events.card(orch, "snip", "Your snip", question[:200], icon="✂", image=image_path,
                       actions=[{"label": "Open image", "open": image_path}])
    except Exception:  # noqa: BLE001
        pass
    if not text:
        _say(orch, "I couldn't read any text in that part of the screen. Snip a part with clear text, like an error message.")
        return
    answer = _ask(orch, "The user selected part of their screen. The text in it (read by OCR, may contain small errors):\n"
                        f"---\n{text[:MAX_CHARS]}\n---\nTheir question: {question}\nAnswer briefly and directly.")
    if answer:
        _say(orch, answer)
    else:
        orch.send_to_ui("SAY", f"**Text in your snip:**\n\n{text[:3000]}")
        _say(orch, "The AI services are busy, so here is the text I read from your snip.")


def forget_context(orch, label: str) -> int:
    """A context chip's ✕: Flexie stops treating that item as 'it'/'that'."""
    label = (label or "").strip()
    if not label:
        return 0
    try:
        return int(orch.ctx.refs.forget(label))
    except Exception as e:  # noqa: BLE001
        logger.debug("forget_context failed: %s", e)
        return 0


MAX_ATTACH_BYTES = 3 * 1024 * 1024


def uploads_dir() -> str:
    """Where the dashboard bridge saves chat attachments (pictures, documents). Shared by both processes."""
    import tempfile
    return os.getenv("FLEXIE_UPLOADS_DIR") or os.path.join(tempfile.gettempdir(), "flexie_uploads")


def run_chat_file(orch, data: dict) -> None:
    threading.Thread(target=_chat_file, args=(orch, data), daemon=True, name="flexie-chat-file").start()


def _chat_file(orch, data: dict) -> None:
    """A file attached in the dashboard chat: text the browser read itself, or a file the bridge saved for us."""
    name = os.path.basename(str(data.get("name") or "file"))[:120] or "file"
    question = str(data.get("question") or "").strip()[:500]
    text = str(data.get("text") or "")
    path = str(data.get("path") or "")
    if path:
        root = os.path.realpath(uploads_dir())
        full = os.path.realpath(path)
        if os.path.commonpath([root, full]) != root or not os.path.isfile(full):
            _say(orch, f"I can't open {name}: it wasn't uploaded through the dashboard.")
            return
        if os.path.splitext(full)[1].lower() in IMAGE_EXT:
            _snip(orch, full, question or "Explain what this shows.")
            return
        text = read_text(full)
    if not text.strip():
        _say(orch, f"{name} has no text I can read.")
        return
    prompt = (f"File '{name}':\n{text[:MAX_CHARS]}\n\n"
              + (f"Question about it: {question}\nAnswer briefly from the file." if question
                 else "Summarise it in 4 to 6 short bullet points."))
    answer = _ask(orch, prompt)
    _say(orch, answer or f"I couldn't get an answer about {name} right now. The AI services may be busy; try again soon.")
