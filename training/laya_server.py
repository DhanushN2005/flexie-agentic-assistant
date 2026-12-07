"""Localhost sidecar that serves the Laya decision layer to Flexie (core/agent/decision.py).

  .venv-train/Scripts/python -m training.laya_server --model training/out/laya-flexie        (token from FLEXIE_LAYA_TOKEN)

Security: binds 127.0.0.1 only, requires the X-Flexie-Token header, accepts only POST /decide with a small JSON body,
never logs request text, and never executes anything: it returns labels and probabilities.

Light on the machine (it shares it with Docker, an editor, notebooks...):
  * the model is loaded on the FIRST request, not at start, and is unloaded after --idle-minutes without one (default 5),
    so an unused Laya holds no memory;
  * the process runs at BELOW-NORMAL priority and uses at most --threads CPU threads (default 2);
  * --device cpu keeps the GPU completely free (slower); default auto uses the GPU when there is one;
  * it exits by itself when the Flexie process that started it (--parent-pid) is gone.
"""
from __future__ import annotations

import argparse
import hmac
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_BODY = 4096


class Lazy:
    """Loads the model on demand, unloads it after idle time. One lock: requests are served one at a time."""

    def __init__(self, model_dir: str, device: str | None, idle_seconds: float):
        self.model_dir, self.device, self.idle = model_dir, device, idle_seconds
        self.model = None
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def decide(self, text: str) -> dict:
        with self.lock:
            if self.model is None:
                from training.laya_eval import FlexieLaya
                self.model = FlexieLaya(self.model_dir, self.device)
            out = self.model.decide(text)
            self.last = time.monotonic()
            return out

    def maybe_unload(self) -> bool:
        with self.lock:
            if self.model is not None and time.monotonic() - self.last > self.idle:
                self.model = None
                import gc
                gc.collect()
                try:
                    import torch
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                except Exception:  # noqa: BLE001
                    pass
                return True
        return False


def make_handler(model, token: str):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):          # never log request text
            return

        def _send(self, code: int, obj: dict):
            body = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            self._send(200 if self.path == "/health" else 404, {"ok": True} if self.path == "/health" else {})

        def do_POST(self):
            if self.path != "/decide":
                return self._send(404, {})
            if token and not hmac.compare_digest(self.headers.get("X-Flexie-Token", ""), token):
                return self._send(403, {})
            n = int(self.headers.get("Content-Length", "0") or 0)
            if n <= 0 or n > MAX_BODY:
                return self._send(413, {})
            try:
                text = str(json.loads(self.rfile.read(n)).get("text", ""))[:600]
                self._send(200, model.decide(text))
            except Exception:  # noqa: BLE001
                self._send(500, {})
    return H


def lower_priority() -> None:
    try:
        if os.name == "nt":
            import ctypes
            BELOW_NORMAL = 0x00004000
            ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), BELOW_NORMAL)
        else:
            os.nice(10)
    except Exception:  # noqa: BLE001
        pass


def process_alive(pid: int) -> bool:
    """True while ``pid`` exists. (os.kill(pid, 0) must NOT be used on Windows: it terminates the process.)"""
    if pid <= 0:
        return True
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(h, ctypes.byref(code))
        k.CloseHandle(h)
        return code.value == 259                          # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="training/out/laya-flexie")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--token", default=os.environ.get("FLEXIE_LAYA_TOKEN", ""))      # env preferred: argv is visible to other processes
    ap.add_argument("--device", default=os.environ.get("FLEXIE_LAYA_DEVICE") or None)
    ap.add_argument("--threads", type=int, default=int(os.environ.get("FLEXIE_LAYA_THREADS", "2")))
    ap.add_argument("--idle-minutes", type=float, default=float(os.environ.get("FLEXIE_LAYA_IDLE_MINUTES", "5")))
    ap.add_argument("--parent-pid", type=int, default=0)
    a = ap.parse_args()
    lower_priority()
    import torch
    torch.set_num_threads(max(1, a.threads))
    lazy = Lazy(a.model, a.device, a.idle_minutes * 60)
    srv = ThreadingHTTPServer(("127.0.0.1", a.port), make_handler(lazy, a.token))

    def watchdog():
        while True:
            time.sleep(15)
            lazy.maybe_unload()
            if a.parent_pid and not process_alive(a.parent_pid):
                os._exit(0)
    threading.Thread(target=watchdog, daemon=True).start()
    print(f"laya decision sidecar on 127.0.0.1:{a.port} (lazy load, {a.threads} threads, idle unload {a.idle_minutes} min)", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
