"""`attnroute ui`: the local dashboard.

Bound to 127.0.0.1 and nothing else. Two things a page on the internet could still try are closed:

  * DNS rebinding (a hostile name that resolves to 127.0.0.1): a request whose Host is not this
    server's own address is refused.
  * cross-site requests: every API call needs a random token that is only in the page itself.

Transcript text is never served: only totals, project names and the notes you saved.
"""

import json
import os
import secrets
import socket
import socketserver
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

CACHE_SECONDS = 60
DAYS = (1, 7, 30, 90)
SWITCHES = {
    "cap_act": ("Shorten long command output",
                "Results over 6,000 characters keep the start and the end. The full text is kept "
                "for up to a day and Claude is told where."),
    "nudge_act": ("Remind Claude to write decisions down",
                  "Each reminder costs one extra model call over the whole context."),
}

_cache: dict = {}
_lock = threading.Lock()


def spend_data(days: int) -> dict:
    from attnroute import spend
    with _lock:                                   # one scan at a time; the second gets the cache
        hit = _cache.get(days)
        if hit and time.monotonic() - hit[0] < CACHE_SECONDS:
            return hit[1]
        data = spend.analyse(days=days)
        _cache[days] = (time.monotonic(), data)
        return data


def switches() -> list:
    from attnroute.levers import resolve
    out = []
    for name, (title, detail) in SWITCHES.items():
        r = resolve(name)
        out.append({"name": name, "title": title, "detail": detail, "on": r["on"],
                    "locked": r["source"] == "env"})
    return out


def recent_notes(limit: int = 6) -> list:
    """The newest notes across sessions and projects."""
    folder = Path.home() / ".claude" / "attn_state" / "sessions"
    try:
        files = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[:60]
    except OSError:
        return []
    notes = []
    for p in files:
        try:
            state = json.loads(p.read_text(encoding="utf-8"))
            notes += [{"kind": str(n.get("kind")), "text": str(n.get("text")),
                       "at": str(n.get("at"))} for n in state.get("notes") or []
                      if not n.get("superseded_by")]
        except (OSError, ValueError, AttributeError):
            continue
    return sorted(notes, key=lambda n: n["at"], reverse=True)[:limit]


class Server(ThreadingHTTPServer):
    # Windows lets two programs listen on one port when this is on, and either may get the request.
    allow_reuse_address = sys.platform != "win32"
    last_request = 0.0

    def server_bind(self):
        if sys.platform == "win32":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # Not HTTPServer's own version: it looks up this computer's full network name, which can
        # be slow and is used for nothing here.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(port: int = 0) -> ThreadingHTTPServer:
    token = secrets.token_urlsafe(24)
    page = (Path(__file__).with_name("ui.html").read_text(encoding="utf-8")
            .replace("__TOKEN__", token))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, status: int, body, kind: str = "application/json"):
            data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src "
                             "'unsafe-inline'; connect-src 'self'; img-src data:; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.end_headers()
            self.wfile.write(data)

        def refused(self, api: bool) -> bool:
            here = self.server.server_address[1]
            self.server.last_request = time.monotonic()
            if self.headers.get("Host") not in (f"127.0.0.1:{here}", f"localhost:{here}"):
                self.send(403, {"error": "wrong host"})
                return True
            given = self.headers.get("X-Attnroute-Token") or ""
            if api and not secrets.compare_digest(given.encode(), token.encode()):
                self.send(403, {"error": "missing token"})
                return True
            return False

        def do_GET(self):
            url = urlsplit(self.path)
            if self.refused(api=url.path != "/"):
                return
            try:
                if url.path == "/":
                    self.send(200, page, "text/html")
                elif url.path == "/api/spend":
                    days = int((parse_qs(url.query).get("days") or ["7"])[0])
                    self.send(200, spend_data(days if days in DAYS else 7))
                elif url.path == "/api/state":
                    self.send(200, {"switches": switches(), "notes": recent_notes()})
                else:
                    self.send(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionError):
                pass
            except Exception as exc:              # noqa: BLE001 - the page shows the reason
                self.send(500, {"error": f"{type(exc).__name__}: {exc}"})

        def do_POST(self):
            if self.refused(api=True):
                return
            try:
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if 0 < size <= 4096 else None
            except ValueError:
                body = None
            ok = (self.path == "/api/switch" and isinstance(body, dict)
                  and body.get("name") in SWITCHES and isinstance(body.get("on"), bool))
            if not ok:
                self.send(400, {"error": "bad request"})
                return
            from attnroute.levers import set_lever
            try:
                set_lever(body["name"], body["on"])
            except OSError as exc:
                self.send(500, {"error": f"could not save: {exc}"})
                return
            self.send(200, {"switches": switches()})

    return Server(("127.0.0.1", port), Handler)


def state_file() -> Path:
    return Path.home() / ".claude" / "attn_state" / "ui.json"


def log_file() -> Path:
    """What a background dashboard printed, for when it did not start."""
    return state_file().with_name("ui.log")


def running() -> str | None:
    """The address of a dashboard of this version that `background` started, if it answers."""
    import urllib.request

    from attnroute import __version__
    try:
        saved = json.loads(state_file().read_text(encoding="utf-8"))
        address = saved["address"]
        if saved["version"] != __version__ or not address.startswith("http://127.0.0.1:"):
            return None
        direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with direct.open(address, timeout=2) as r:
            return address if b"<title>attnroute</title>" in r.read(4000) else None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def background(open_browser: bool = True, wait: float = 15) -> str | None:
    """Start the dashboard on its own, or find the one already running. -> its address

    For an assistant that opens it for somebody: this returns at once, and the server stops by
    itself a while after the page is closed.
    """
    address = running()
    if address is None:
        state_file().unlink(missing_ok=True)
        command = [sys.executable, "-m", "attnroute.cli", "ui", "--no-open", "--idle", "15"]
        log_file().parent.mkdir(parents=True, exist_ok=True)
        with open(log_file(), "w", encoding="utf-8") as log:
            quiet = {"stdin": subprocess.DEVNULL, "stdout": log, "stderr": log,
                     "cwd": str(Path.home())}
            if sys.platform == "win32":
                # Out of the caller's job where that is allowed, or it would end with the caller.
                flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
                try:
                    subprocess.Popen(command, creationflags=flags
                                     | subprocess.CREATE_BREAKAWAY_FROM_JOB, **quiet)
                except OSError:
                    subprocess.Popen(command, creationflags=flags, **quiet)
            else:
                subprocess.Popen(command, start_new_session=True, **quiet)
        end = time.monotonic() + wait
        while address is None and time.monotonic() < end:
            time.sleep(0.2)
            address = running()
    if address and open_browser:
        webbrowser.open(address)
    return address


def _stop_when_idle(server: Server, minutes: float) -> None:
    while time.monotonic() - server.last_request < minutes * 60:
        time.sleep(min(20, minutes * 60 / 4))
    server.shutdown()


def serve(port: int = 0, open_browser: bool = True, idle: float = 0) -> int:
    from attnroute import __version__
    from attnroute.compat import safe_atomic_write
    try:
        server = make_server(port)
    except OSError as exc:
        print(f"Could not open port {port}: {exc}")
        return 1
    address = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"attnroute dashboard: {address}\nOnly this computer can open it. Ctrl+C stops it.",
          flush=True)
    if idle:
        server.last_request = time.monotonic()
        safe_atomic_write(state_file(), json.dumps(
            {"address": address, "version": __version__, "pid": os.getpid()}))
        threading.Thread(target=_stop_when_idle, args=(server, idle), daemon=True).start()
    if open_browser:
        webbrowser.open(address)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0
