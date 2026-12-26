"""
Dashboard Server — WebSocket + HTTP for the LOTUS Agent browser UI.

Responsibilities:
  - Serve dashboard.html and any static assets at http://localhost:<http_port>/.
  - Serve generated media (images) under /projects/* — mapped to
    ~/LotusAgent/Projects so dashboard.html can render <img> tags without
    running into the file:// → http:// cross-origin block.
  - Broadcast agent events (user commands, tool calls, results, responses)
    to every connected WebSocket client.
  - Relay incoming commands typed in the dashboard back to the agent via a
    registered callback, so the dashboard SEND button is fully functional.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import os
import re
import secrets
import threading
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Optional

# Try websockets, graceful fallback
ws_module = None
try:
    import websockets
    ws_module = websockets
except ImportError:
    pass


PROJECTS_ROOT = os.path.expanduser("~/LotusAgent/Projects")


# ── Flow backfill job (see flow_backfill.py) ────────────────────────────────
# One at a time, deliberately: the backfill drives the single CDP Chrome, so
# two concurrent jobs would fight over the same browser. `_FLOW_JOB` is the
# whole state machine — the dashboard polls /api/flow/status for progress.
_FLOW_JOB = {
    "running": False,
    "url": "",
    "folder": "",
    "dest": "",
    "phase": "idle",      # idle | enumerating | downloading | done | error
    "total": 0,
    "saved": 0,
    "skipped": 0,
    "failed": 0,
    "last": "",
    "error": "",
    "started_at": "",
    "finished_at": "",
    "cancel": False,
    "cancelled": False,
    "found_images": 0,
    "found_videos": 0,
}
_FLOW_JOB_LOCK = threading.Lock()


def _flow_job_start(url: str, dest: Optional[str] = None,
                    only: Optional[str] = None) -> dict:
    """Kick off a flow_backfill run on a daemon thread. Returns the job dict.

    Progress is reported by tailing flow_backfill's own stdout — it already
    prints one structured line per asset, so a progress callback would only
    duplicate it. The thread rewrites _FLOW_JOB as those lines arrive.
    """
    import io, re as _re, contextlib, sys as _sys

    # Grab the REAL stdout before anything redirects it. _Tap.write()
    # echoes each line so the mother's own log keeps working — and if it
    # echoed via print()/sys.stdout it would re-enter itself, because that
    # is exactly what redirect_stdout has pointed at the tap. That
    # recursion is not theoretical: it raised RecursionError one second
    # into the first real job and downloaded nothing.
    _real_stdout = _sys.stdout
    with _FLOW_JOB_LOCK:
        if _FLOW_JOB["running"]:
            return dict(_FLOW_JOB, error="a backfill is already running")
        _FLOW_JOB.update({
            "running": True, "url": url, "folder": "", "dest": "",
            "phase": "enumerating", "total": 0, "saved": 0, "skipped": 0,
            "failed": 0, "last": "", "error": "",
            "cancel": False, "cancelled": False,
            "found_images": 0, "found_videos": 0,
            "started_at": datetime.now().isoformat(timespec="seconds"),
            "finished_at": "",
        })

    class _Tap(io.TextIOBase):
        """Parse flow_backfill's log lines into job state as they're written."""
        def write(self, text):
            for line in str(text).splitlines():
                if not line.strip():
                    continue
                try:                          # echo to the mother's own log
                    _real_stdout.write(line + "\n")
                    _real_stdout.flush()
                except Exception:
                    pass                      # dead pipe — keep going
                _FLOW_JOB["last"] = line
                # Live discovery counts — without these the panel sits at
                # 0/0 for the whole census and looks hung.
                m = _re.search(r"…(\d+) image\(s\) so far", line)
                if m:
                    _FLOW_JOB["found_images"] = int(m.group(1))
                m = _re.search(r"…(\d+) video\(s\) (?:so far|found)", line)
                if m:
                    _FLOW_JOB["found_videos"] = int(m.group(1))
                m = _re.search(r"(\d+) image\(s\) found — starting downloads", line)
                if m:
                    _FLOW_JOB["found_images"] = int(m.group(1))
                    _FLOW_JOB["total"] = int(m.group(1))
                    _FLOW_JOB["phase"] = "downloading"
                if "scanning for clips" in line:
                    _FLOW_JOB["phase"] = "scanning clips"
                m = _re.search(r"\[vid (\d+)/(\d+)\]", line)
                if m:
                    _FLOW_JOB["phase"] = "downloading"
                    _FLOW_JOB["total"] = (_FLOW_JOB.get("found_images") or 0) + int(m.group(2))
                if line.startswith("[flow-backfill] destination: "):
                    d = line.split("destination: ", 1)[1].strip()
                    _FLOW_JOB["dest"] = d
                    _FLOW_JOB["folder"] = os.path.basename(d)
                if "saved →" in line:
                    _FLOW_JOB["saved"] += 1
                    _FLOW_JOB["phase"] = "downloading"
                elif "— skip" in line:
                    _FLOW_JOB["skipped"] += 1
                elif "download failed" in line or "no detail view" in line:
                    _FLOW_JOB["failed"] += 1
            return len(str(text))

    def _worker():
        try:
            import flow_backfill
            tap = _Tap()
            with contextlib.redirect_stdout(tap):
                flow_backfill.backfill(
                    url, dest=dest, only=only, verbose=True,
                    should_cancel=lambda: bool(_FLOW_JOB.get("cancel")))
            _FLOW_JOB["phase"] = "cancelled" if _FLOW_JOB.get("cancel") else "done"
            _FLOW_JOB["cancelled"] = bool(_FLOW_JOB.get("cancel"))
        except Exception as e:
            _FLOW_JOB["phase"] = "error"
            _FLOW_JOB["error"] = f"{type(e).__name__}: {e}"
            print(f"[flow-job] FAILED: {e}", flush=True)
        finally:
            _FLOW_JOB["running"] = False
            _FLOW_JOB["finished_at"] = datetime.now().isoformat(timespec="seconds")

    threading.Thread(target=_worker, daemon=True,
                     name="flow-backfill").start()
    return dict(_FLOW_JOB)
TOKEN_PATH = Path(os.path.expanduser("~/.lotus_auth/token.txt"))


def get_or_create_token() -> str:
    """Return the mother's shared auth token, generating it on first call.

    Stored at ~/.lotus_auth/token.txt (same directory as voiceprints, 0600
    perms). Clients must include this token in the first WebSocket message
    they send, or they get disconnected.
    """
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    if TOKEN_PATH.exists():
        tok = TOKEN_PATH.read_text().strip()
        if tok:
            return tok
    tok = secrets.token_urlsafe(32)
    TOKEN_PATH.write_text(tok)
    try:
        os.chmod(TOKEN_PATH, 0o600)
    except OSError:
        pass
    return tok


class DashboardServer:
    def __init__(self, ws_port: int = 8765, http_port: int = 8766,
                 bind: str = "0.0.0.0", require_token: bool = True):
        self.ws_port = ws_port
        self.http_port = http_port
        self.bind = bind                  # 0.0.0.0 = accept LAN connections
        self.require_token = require_token
        self.token = get_or_create_token() if require_token else None
        self.clients: set = set()         # authenticated only
        self._running = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # Snapshot of the current pipeline state, so a dashboard that
        # reconnects mid-pipeline picks up where we left off.
        self.last_pipeline_state: Optional[dict] = None
        # Snapshot of the most recent pipeline_list broadcast so dashboard
        # reconnects (Cmd+R) and fresh boots replay the multi-pipeline
        # registry. Without this, the All-Pipelines overview shows cards
        # via /api/pipelines but liveIds stays empty → cards aren't
        # clickable.
        self.last_pipeline_list: Optional[dict] = None
        # Callback the agent registers to provide a live queue snapshot
        # (cross-pipeline frames + pending approved prompts) for the
        # Queue tab. server.py is decoupled from LotusPhase1 so it can't
        # reach into _pipelines on its own — the agent injects this fn.
        self.queue_snapshot_fn = None
        # Unique-per-process server boot id. Dashboard compares it across
        # reconnects; if it changes, the mother has restarted and the
        # dashboard auto-reloads to pick up any HTML/UI changes.
        self.boot_id = secrets.token_hex(6)

        # Callback invoked when dashboard sends a user_command.
        # Signature: on_command(text: str) -> None
        self.on_command: Optional[Callable[[str], None]] = None
        # Callback for interactive-pipeline messages from dashboard.
        # Signature: on_pipeline(action: str, payload: dict) -> None
        self.on_pipeline: Optional[Callable[[str, dict], None]] = None
        # Callback for dashboard "direct_action" messages — deterministic
        # tool-invocation that bypasses Gemma's tool-routing so UI buttons
        # are never misrouted. Signature: on_direct_action(action, payload).
        self.on_direct_action: Optional[Callable[[str, dict], None]] = None
        # Callback for manual frame uploads — user drops a file for a single
        # failed frame via /api/frame-upload. Mother moves it into the
        # target Post{N}/Frame{M}.png slot and marks source=manual.
        # Signature: on_frame_upload(frame_id, src_path, new_name) -> (ok, msg)
        self.on_frame_upload: Optional[Callable[[str, str, Optional[str]],
                                                 tuple]] = None

    def start(self) -> None:
        """Start WebSocket + HTTP servers in background threads (non-blocking)."""
        if not ws_module:
            print("  ℹ️  Dashboard disabled (pip install websockets to enable)")
            return

        threading.Thread(target=self._run_ws, daemon=True).start()
        threading.Thread(target=self._run_http, daemon=True).start()

        self._running = True
        print(f"  📊 Dashboard: http://localhost:{self.http_port}/dashboard.html")
        print(f"  🔌 WebSocket: ws://localhost:{self.ws_port}")
        if self.require_token:
            # Never print the token itself — ~/.lotus_run.log is world-readable
            # and gets rotated into copies that keep it forever.
            print(f"  🔑 Auth token for clients: stored at {TOKEN_PATH}\n")
        else:
            print()

    # ── WebSocket ────────────────────────────────────────────────────────

    def _run_ws(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._ws_server())
        except OSError as e:
            # EADDRINUSE: another (likely stale/orphaned) mother already owns
            # this port. Fail LOUD — a silently-dead WS thread leaves the new
            # mother half-started while the dashboard talks to the orphan,
            # which is what made every dashboard action vanish with no error.
            self._running = False
            print(f"❌ WebSocket server could NOT bind ws://{self.bind}:{self.ws_port} — {e}\n"
                  f"   Another LOTUS mother is probably already running. "
                  f"Stop it (pkill -f 'lotus-mother') and relaunch.", flush=True)

    async def _ws_server(self) -> None:
        async def handler(websocket):
            # 1) Require auth as the VERY first message from the client.
            authed = not self.require_token
            if self.require_token:
                await websocket.send(json.dumps({
                    "type": "auth_required",
                    "message": "Send {type:'auth', token:'<token>'} as first message",
                }))
                try:
                    first = await asyncio.wait_for(websocket.recv(), timeout=10)
                    data = json.loads(first)
                    if data.get("type") == "auth" and hmac.compare_digest(
                            str(data.get("token") or ""), self.token):
                        authed = True
                        await websocket.send(json.dumps({
                            "type": "auth_ok",
                            "message": "Authenticated",
                        }))
                    else:
                        await websocket.send(json.dumps({
                            "type": "auth_failed",
                            "message": "Invalid token",
                        }))
                        await websocket.close()
                        return
                except (asyncio.TimeoutError, json.JSONDecodeError, Exception):
                    try: await websocket.close()
                    except Exception: pass
                    return

            # 2) Authenticated — register and stream events
            self.clients.add(websocket)
            try:
                await websocket.send(json.dumps({
                    "type": "connected",
                    "message": "LOTUS Agent dashboard connected",
                    "boot_id": self.boot_id,
                }))
                # Replay the current pipeline state to the new client so
                # reconnects (Cmd+R) pick up mid-pipeline cleanly.
                if self.last_pipeline_state:
                    await websocket.send(json.dumps(self.last_pipeline_state))
                # Replay the multi-pipeline registry list too so the
                # All-Pipelines overview's liveIds populates immediately.
                if self.last_pipeline_list:
                    await websocket.send(json.dumps(self.last_pipeline_list))
                async for message in websocket:
                    try:
                        data = json.loads(message)
                    except json.JSONDecodeError:
                        continue
                    msg_type = data.get("type", "")
                    if msg_type == "user_command" and self.on_command:
                        text = data.get("text", "").strip()
                        if text:
                            threading.Thread(
                                target=self.on_command,
                                args=(text,),
                                daemon=True,
                            ).start()
                    elif msg_type.startswith("pipeline_") and self.on_pipeline:
                        # Strip 'pipeline_' prefix so callback gets 'approve_prompt' etc.
                        action = msg_type[len("pipeline_"):]
                        payload = {k: v for k, v in data.items() if k != "type"}
                        threading.Thread(
                            target=self.on_pipeline,
                            args=(action, payload),
                            daemon=True,
                        ).start()
                    elif msg_type == "direct_action" and self.on_direct_action:
                        action = (data.get("action") or "").strip()
                        payload = {k: v for k, v in data.items()
                                   if k not in ("type", "action")}
                        if action:
                            threading.Thread(
                                target=self.on_direct_action,
                                args=(action, payload),
                                daemon=True,
                            ).start()
            finally:
                self.clients.discard(websocket)

        async with ws_module.serve(handler, self.bind, self.ws_port):
            await asyncio.Future()  # run forever

    # ── HTTP (static files + /projects/ mount) ───────────────────────────

    def _run_http(self) -> None:
        dashboard_dir = os.path.dirname(os.path.abspath(__file__))
        # Capture the DashboardServer instance for nested Handler methods.
        # IMPORTANT: do NOT name this `server` — BaseHTTPRequestHandler
        # defines `self.server` on the request handler, so a bare `server`
        # reference inside a handler method resolves to the HTTPServer, not
        # the enclosing closure, and our callback lookup silently finds None.
        dashboard_self = self

        def _live_projects_root() -> str:
            """Re-read projects_root from lotus_config on every request so
            changing the root in the dashboard takes effect immediately,
            without a mother restart."""
            try:
                import lotus_config as _lc
                return os.path.expanduser(
                    _lc.load()["image"].get("projects_root", PROJECTS_ROOT)
                )
            except Exception:
                return PROJECTS_ROOT

        class Handler(SimpleHTTPRequestHandler):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, directory=dashboard_dir, **kwargs)

            # ── Auth + CORS ──────────────────────────────────────────────
            # The HTTP server listens on every interface, so /api, /projects
            # and /recordings need the same token as the WebSocket. Clients
            # present it as "Authorization: Bearer <token>" or via the
            # lotus_session cookie, which is set whenever a request carries a
            # valid token (Electron opens /?token=…; the UI also POSTs
            # /api/session). <img>/<video> can't send headers, hence the
            # cookie; SameSite=Strict keeps other websites from riding it.
            _GATED = ("/api/", "/projects/", "/recordings/")
            _COOKIE = "lotus_session"
            _ALLOWED_ORIGINS = {
                f"http://localhost:{dashboard_self.http_port}",
                f"http://127.0.0.1:{dashboard_self.http_port}",
                "http://localhost:5173", "http://127.0.0.1:5173",
            }

            def _token_eq(self, got: str) -> bool:
                want = dashboard_self.token or ""
                return bool(want) and hmac.compare_digest(got or "", want)

            def _presented_token(self) -> str:
                """A valid token from header or ?token= (not the cookie)."""
                h = self.headers.get("Authorization", "")
                if h.startswith("Bearer ") and self._token_eq(h[7:].strip()):
                    return h[7:].strip()
                q = self.path.split("?", 1)[1] if "?" in self.path else ""
                from urllib.parse import parse_qs
                for t in parse_qs(q).get("token", []):
                    if self._token_eq(t):
                        return t
                return ""

            def _cookie_token(self) -> str:
                from http.cookies import SimpleCookie
                try:
                    c = SimpleCookie(self.headers.get("Cookie", ""))
                except Exception:
                    return ""
                m = c.get(self._COOKIE)
                return m.value if m else ""

            def _auth_ok(self) -> bool:
                if not dashboard_self.require_token:
                    return True
                if not self.path.split("?", 1)[0].startswith(self._GATED):
                    return True
                return bool(self._presented_token()) or \
                    self._token_eq(self._cookie_token())

            def _deny(self) -> None:
                body = b'{"error": "unauthorized"}'
                self.send_response(401)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_HEAD(self):
                if not self._auth_ok():
                    return self._deny()
                return super().do_HEAD()

            @staticmethod
            def _contained(root: str, rel: str) -> str:
                # normpath keeps leading "..", so "/recordings/../token.txt"
                # used to escape the mount and serve any file under ~.
                # Resolve symlinks too, then refuse anything outside root —
                # the sentinel never exists, so the caller 404s.
                root = os.path.realpath(root)
                p = os.path.realpath(os.path.join(root, rel.lstrip("/")))
                if os.path.commonpath([p, root]) != root:
                    return os.path.join(root, ".lotus-path-refused")
                return p

            def translate_path(self, path: str) -> str:
                if path.startswith("/projects/"):
                    rel = path[len("/projects/"):]
                    if "?" in rel:
                        rel = rel.split("?", 1)[0]
                    return self._contained(_live_projects_root(), rel)
                # /recordings/<name>.wav → ~/.lotus_auth/recordings/<name>.wav
                if path.startswith("/recordings/"):
                    rel = path[len("/recordings/"):]
                    if "?" in rel: rel = rel.split("?", 1)[0]
                    return self._contained(
                        os.path.expanduser("~/.lotus_auth/recordings"), rel)
                return super().translate_path(path)

            def _serve_with_ranges(self, fs_path: str, ctype: str) -> bool:
                """Serve a file with HTTP Range support so HTML5 <audio>
                elements can seek and enable the play button. Returns True
                if handled, False to fall through to the default handler."""
                if not os.path.isfile(fs_path):
                    return False
                size = os.path.getsize(fs_path)
                rng = self.headers.get("Range", "").strip()
                start, end = 0, size - 1
                if rng.startswith("bytes="):
                    try:
                        s, e = rng[6:].split("-", 1)
                        if s: start = int(s)
                        if e: end = int(e)
                        if start < 0 or end >= size or start > end:
                            self.send_response(416)  # Range Not Satisfiable
                            self.send_header("Content-Range", f"bytes */{size}")
                            self.end_headers(); return True
                        self.send_response(206)
                        self.send_header("Content-Range",
                                         f"bytes {start}-{end}/{size}")
                    except Exception:
                        self.send_response(200)
                else:
                    self.send_response(200)
                length = end - start + 1
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(length))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if self.command == "HEAD":
                    return True
                with open(fs_path, "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(64 * 1024, remaining))
                        if not chunk: break
                        try: self.wfile.write(chunk)
                        except (BrokenPipeError, ConnectionResetError): break
                        remaining -= len(chunk)
                return True

            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.end_headers()

            def do_POST(self):
                if not self._auth_ok():
                    return self._deny()
                if self.path.split("?", 1)[0] == "/api/session":
                    # Valid token → end_headers sets the session cookie.
                    self.send_response(204)
                    self.end_headers()
                    return
                # Instagram/YouTube comment drafts + audits (lotus_social).
                import lotus_social as _social
                if _social.handle_http(self, "POST"):
                    return
                # Video ad renders (lotus_ads / lotus-ads Remotion template).
                import lotus_ads_api as _ads
                if _ads.handle_http(self, "POST"):
                    return
                # Publish queue: Shorts -> YouTube + Instagram via vidIQ (lotus_publish).
                import lotus_publish as _publish
                if _publish.handle_http(self, "POST"):
                    return
                # Cinematic films (lotus_film / the cinematic-film skill), phase 3.
                import lotus_film as _film
                if _film.handle_http(self, "POST"):
                    return
                # Reveal an already-saved frame in the OS file manager (Finder
                # on macOS). The frame is rendered straight to the project
                # folder, so the UI's old "download" affordance — which popped a
                # save-location dialog in both the desktop app and the browser —
                # was wrong. This reveals the existing file instead. Body:
                # {"path": "<absolute>"} or {"path": "/projects/<rel>"}.
                if self.path.startswith("/api/reveal"):
                    try:
                        import subprocess, sys as _sys
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length) if length > 0 else b"{}"
                        req = json.loads(raw or b"{}")
                        raw_path = (req.get("path") or "").strip()
                        root = os.path.realpath(_live_projects_root())
                        if raw_path.startswith("/projects/"):
                            raw_path = os.path.join(root, raw_path[len("/projects/"):])
                        target = os.path.realpath(os.path.expanduser(raw_path))

                        def _reply(code, obj):
                            body = json.dumps(obj).encode()
                            self.send_response(code)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)

                        # Guard: only reveal files inside the projects root.
                        try:
                            inside = os.path.commonpath([target, root]) == root
                        except ValueError:
                            inside = False
                        if not raw_path or not inside:
                            _reply(403, {"error": "path outside projects root"}); return
                        if not os.path.exists(target):
                            _reply(404, {"error": "not found"}); return
                        if _sys.platform == "darwin":
                            subprocess.Popen(["open", "-R", target])
                        elif _sys.platform == "win32":
                            subprocess.Popen(["explorer", f"/select,{target}"])
                        else:
                            subprocess.Popen(["xdg-open", os.path.dirname(target)])
                        _reply(200, {"ok": True, "revealed": target}); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                # Frame upload — user provides a manually-generated image for
                # a specific failed frame. Query: ?frame_id=fX&new_name=foo.png
                # Body: raw image bytes (PNG/JPEG). We write to a temp file
                # then hand the path to the mother's on_frame_upload callback
                # which moves it into the correct Post{N}/Frame{M}.png slot.
                if self.path.startswith("/api/frame-upload"):
                    try:
                        from urllib.parse import urlparse, parse_qs
                        qs = parse_qs(urlparse(self.path).query)
                        frame_id = (qs.get("frame_id", [""])[0]).strip()
                        new_name = (qs.get("new_name", [""])[0]).strip() or None
                        force    = (qs.get("force", ["0"])[0]) == "1"
                        if not frame_id:
                            self.send_response(400); self.end_headers()
                            self.wfile.write(b'{"error":"missing frame_id"}'); return
                        length = int(self.headers.get("Content-Length", "0"))
                        if length <= 0 or length > 50 * 1024 * 1024:
                            self.send_response(400); self.end_headers()
                            self.wfile.write(b'{"error":"bad length"}'); return
                        uploads_dir = os.path.expanduser("~/LotusAgent/uploads")
                        os.makedirs(uploads_dir, exist_ok=True)
                        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                        tmp_path = os.path.join(
                            uploads_dir, f"frameupload_{ts}_{frame_id}.png")
                        remaining = length
                        with open(tmp_path, "wb") as f:
                            while remaining > 0:
                                chunk = self.rfile.read(min(65536, remaining))
                                if not chunk: break
                                f.write(chunk)
                                remaining -= len(chunk)
                        cb = getattr(dashboard_self, "on_frame_upload", None)
                        if not cb:
                            self.send_response(500); self.end_headers()
                            self.wfile.write(b'{"error":"no upload handler registered"}')
                            try: os.unlink(tmp_path)
                            except Exception: pass
                            return
                        ok, data = cb(frame_id, tmp_path, new_name, force)
                        # Decide status code:
                        #   - 200 on success
                        #   - 409 Conflict when target file exists and caller
                        #     didn't force/rename (UI shows the modal)
                        #   - 400 on any other validation error
                        if ok:
                            status = 200
                        elif isinstance(data, dict) and data.get("collision"):
                            status = 409
                        else:
                            status = 400
                        payload = {"ok": ok, **(data if isinstance(data, dict) else {"message": str(data)})}
                        body = json.dumps(payload).encode()
                        self.send_response(status)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        # Clean up temp file if the mother didn't move it.
                        try:
                            if os.path.exists(tmp_path):
                                os.unlink(tmp_path)
                        except Exception: pass
                        return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                if self.path.startswith("/api/flow/cancel"):
                    # Cooperative stop: the worker checks this between assets,
                    # so an in-flight download finishes rather than leaving a
                    # half-written file. The manifest makes the next run resume.
                    _FLOW_JOB["cancel"] = True
                    body = json.dumps(dict(_FLOW_JOB)).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body); return

                if self.path.startswith("/api/flow/backfill"):
                    # Start a Flow project backfill (flow_backfill.py). Body:
                    # {"url": "<flow project url>", "dest": "<folder>"?,
                    #  "only": "image"|"video"?}
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length) if length > 0 else b"{}"
                        payload = json.loads(raw or b"{}")
                        url = (payload.get("url") or "").strip()
                        dest = (payload.get("dest") or "").strip() or None
                        only = (payload.get("only") or "").strip() or None
                        if not url:
                            body = json.dumps({"error": "url is required"}).encode()
                            self.send_response(400)
                        else:
                            job = _flow_job_start(url, dest=dest, only=only)
                            if job.get("error") == "a backfill is already running":
                                body = json.dumps(job).encode()
                                self.send_response(409)
                            else:
                                body = json.dumps(job).encode()
                                self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                if self.path.startswith("/api/config/video-pipeline"):
                    # Live switch of the video-gen engine (flow | grok).
                    # Mirrors /api/config/pipeline for video; persists to
                    # ~/.lotus_config.json under video.pipeline; takes effect
                    # on the next _gen_video call (no restart needed).
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length) if length > 0 else b"{}"
                        payload = json.loads(raw or b"{}")
                        choice = (payload.get("pipeline") or "").strip().lower()
                        valid = {"flow", "grok"}
                        if choice not in valid:
                            body = json.dumps({
                                "error": f"pipeline must be one of {sorted(valid)}",
                            }).encode()
                            self.send_response(400)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        import lotus_config as _lc
                        cfg = _lc.load()
                        cfg.setdefault("video", {})["pipeline"] = choice
                        _lc.save(cfg)
                        try:
                            dashboard_self.broadcast({
                                "type": "config_updated",
                                "config": {"video": {"pipeline": choice}},
                                "message": f"Video pipeline switched to {choice!r}",
                            })
                        except Exception:
                            pass
                        body = json.dumps({"ok": True, "pipeline": choice}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                if self.path.startswith("/api/config/pipeline"):
                    # Live switch of the image-gen pipeline (playwright |
                    # human | api). Persists to ~/.lotus_config.json so the
                    # next agent restart picks it up; takes effect on the
                    # next _gen_image call (no restart needed). The user
                    # asked for this as a safety lever — flip away from a
                    # failing engine without killing the agent.
                    try:
                        length = int(self.headers.get("Content-Length", "0"))
                        raw = self.rfile.read(length) if length > 0 else b"{}"
                        payload = json.loads(raw or b"{}")
                        choice = (payload.get("pipeline") or "").strip().lower()
                        # Must track agent_phase1._GEN_ENGINES. 'flow' (Google
                        # Flow / Nano Banana, 2K) was added to the engine map
                        # but never here, so the UI could not switch to it —
                        # the endpoint 400'd on a perfectly valid engine.
                        valid = {"playwright", "human", "api", "flow"}
                        if choice not in valid:
                            body = json.dumps({
                                "error": f"pipeline must be one of {sorted(valid)}",
                            }).encode()
                            self.send_response(400)
                            self.send_header("Content-Type", "application/json")
                            self.send_header("Content-Length", str(len(body)))
                            self.end_headers()
                            self.wfile.write(body)
                            return
                        import lotus_config as _lc
                        cfg = _lc.load()
                        cfg.setdefault("image", {})["pipeline"] = choice
                        _lc.save(cfg)
                        try:
                            dashboard_self.broadcast({
                                "type": "config_updated",
                                "config": {"pipeline": choice},
                                "message": f"Image pipeline switched to {choice!r}",
                            })
                        except Exception:
                            pass
                        warning = None
                        if choice == "api":
                            import gemini_api
                            keys = gemini_api._resolve_api_keys()
                            res = gemini_api.test_key(keys[0]) if keys else {
                                "ok": False, "error": "No Gemini API key saved"}
                            if gemini_api.images_left() == 0:
                                warning = "The API image limit is used up."
                            elif not res.get("ok"):
                                warning = res.get("error")
                        body = json.dumps({"ok": True, "pipeline": choice,
                                           "warning": warning}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                if self.path.startswith("/api/upload"):
                    try:
                        from urllib.parse import urlparse, parse_qs
                        qs = parse_qs(urlparse(self.path).query)
                        name = (qs.get("name", ["upload.bin"])[0]).replace("/", "_").replace("..", "_")
                        length = int(self.headers.get("Content-Length", "0"))
                        if length <= 0 or length > 50 * 1024 * 1024:
                            self.send_response(400); self.end_headers()
                            self.wfile.write(b'{"error":"bad length"}'); return
                        uploads_dir = os.path.expanduser("~/LotusAgent/uploads")
                        os.makedirs(uploads_dir, exist_ok=True)
                        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                        fname = f"{ts}_{name}"
                        dest = os.path.join(uploads_dir, fname)
                        remaining = length
                        with open(dest, "wb") as f:
                            while remaining > 0:
                                chunk = self.rfile.read(min(65536, remaining))
                                if not chunk: break
                                f.write(chunk)
                                remaining -= len(chunk)
                        # Auto-classify so the dashboard can warn when the
                        # user uploaded the wrong file. Heuristic is instant
                        # for the known schemas; Gemma is only called when
                        # the heuristic is silent. Either way, this is
                        # advisory — the user can override.
                        classification = {"verdict": "uncertain",
                                          "confidence": 0.0,
                                          "reason": "classifier disabled",
                                          "source": "fallback"}
                        try:
                            import lotus_file_classifier as _cls
                            classification = _cls.classify_file(dest)
                        except Exception as e:
                            classification["reason"] = f"classifier error ({type(e).__name__})"
                        body = json.dumps({
                            "path": dest, "name": fname, "size": length,
                            "classification": classification,
                        }).encode()
                        # Tell every connected dashboard the file landed.
                        # The agent will broadcast `parsing_started` when
                        # parsing kicks off, but the user also wants
                        # immediate confirmation that the upload itself
                        # succeeded. Best-effort — never block on this.
                        try:
                            dashboard_self.broadcast({
                                "type": "upload_received",
                                "name": fname, "path": dest, "size": length,
                                "classification": classification,
                                "message": f"Uploaded {fname} ({length} bytes)",
                            })
                        except Exception:
                            pass
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                        return
                self.send_response(404); self.end_headers()

            def do_GET(self):
                # Redirect / and /dashboard.html to the polished React build
                # (lotus-ui) so clients always land on the newest UI.
                # Compare the path portion only — query strings like ?token=
                # must not defeat the redirect.
                path_only = self.path.split("?", 1)[0]
                if path_only in ("/", "/dashboard", "/dashboard.html"):
                    query = self.path[len(path_only):]
                    self.send_response(302)
                    self.send_header("Location", "/lotus-ui/dist/index.html" + query)
                    self.end_headers()
                    return
                if not self._auth_ok():
                    return self._deny()
                import lotus_social as _social
                if _social.handle_http(self, "GET"):
                    return
                import lotus_ads_api as _ads
                if _ads.handle_http(self, "GET"):
                    return
                # Publish queue: Shorts -> YouTube + Instagram via vidIQ (lotus_publish).
                import lotus_publish as _publish
                if _publish.handle_http(self, "GET"):
                    return
                # Cinematic films (lotus_film / the cinematic-film skill), phase 3.
                import lotus_film as _film
                if _film.handle_http(self, "GET"):
                    return
                if self.path.startswith("/api/flow/status"):
                    body = json.dumps(dict(_FLOW_JOB)).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body); return

                if self.path.startswith("/api/flow/folders"):
                    # Every folder that holds a backfill manifest, newest
                    # first — lets the dashboard switch between the results
                    # of different Flow projects without re-running anything.
                    try:
                        _root = _live_projects_root()
                        out = []
                        for d in os.listdir(_root):
                            mf = os.path.join(_root, d, ".flow_backfill.json")
                            if not os.path.isfile(mf):
                                continue
                            n_img = n_vid = 0
                            try:
                                with open(mf) as fh:
                                    mm = json.load(fh)
                                for k, v in mm.items():
                                    if k == "_enum":
                                        continue
                                    # Pre-sequential-naming manifests stored a
                                    # bare path string; infer kind from it.
                                    if isinstance(v, str):
                                        kind = ("video" if v.lower().endswith(
                                            (".mp4", ".webm", ".mov")) else "image")
                                    elif isinstance(v, dict):
                                        kind = v.get("kind") or "image"
                                    else:
                                        continue
                                    if kind == "video":
                                        n_vid += 1
                                    else:
                                        n_img += 1
                            except Exception:
                                pass
                            out.append({"folder": d, "images": n_img,
                                        "videos": n_vid,
                                        "mtime": os.path.getmtime(mf)})
                        out.sort(key=lambda r: -r["mtime"])
                        body = json.dumps({"folders": out}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return

                if self.path.startswith("/api/flow/assets"):
                    # Grid data for a backfilled folder: every still and clip
                    # under <projects_root>/<folder>, newest-looking order kept
                    # stable by name. Mirrors /api/pipelines/<id>/frames but
                    # includes video, which that endpoint deliberately skips.
                    try:
                        from urllib.parse import urlparse, parse_qs
                        qs = parse_qs(urlparse(self.path).query)
                        folder = (qs.get("folder", [""])[0] or "").strip()
                        if not folder:
                            folder = _FLOW_JOB.get("folder") or ""
                        if not folder:
                            # No folder asked for and no live job: show the most
                            # recent backfill. Its manifest is the marker — the
                            # projects root is full of pipeline folders that
                            # this view has nothing to do with.
                            try:
                                _root = _live_projects_root()
                                _cands = []
                                for _d in os.listdir(_root):
                                    _m = os.path.join(_root, _d, ".flow_backfill.json")
                                    if os.path.isfile(_m):
                                        _cands.append((os.path.getmtime(_m), _d))
                                if _cands:
                                    folder = max(_cands)[1]
                            except Exception:
                                pass
                        root = _live_projects_root()
                        base = os.path.join(root, folder) if folder else ""
                        assets = []
                        # Files are named Frame1/Clip1… now, so the human
                        # label lives in the manifest. Map basename→caption.
                        _caps = {}
                        try:
                            _mf = os.path.join(base, ".flow_backfill.json")
                            if base and os.path.isfile(_mf):
                                with open(_mf) as _fh:
                                    _m = json.load(_fh)
                                for _k, _v in _m.items():
                                    if _k == "_enum" or not isinstance(_v, dict):
                                        continue
                                    _pth = _v.get("path") or ""
                                    if _pth:
                                        _caps[os.path.basename(_pth)] = _v.get("caption") or ""
                        except Exception:
                            _caps = {}
                        if base and os.path.isdir(base):
                            for r, _, files in os.walk(base):
                                for fn in sorted(files):
                                    low = fn.lower()
                                    if low.endswith((".png", ".jpg", ".jpeg", ".webp")):
                                        kind = "image"
                                    elif low.endswith((".mp4", ".webm", ".mov", ".gif")):
                                        kind = "video"
                                    else:
                                        continue
                                    fpath = os.path.join(r, fn)
                                    rel = os.path.relpath(fpath, root).replace(os.sep, "/")
                                    section = os.path.relpath(r, base).replace(os.sep, "/")
                                    if section == ".":
                                        section = ""
                                    try:
                                        size = os.path.getsize(fpath)
                                    except OSError:
                                        size = 0
                                    assets.append({
                                        "name": fn,
                                        "caption": _caps.get(fn, ""),
                                        "kind": kind,
                                        "section": section,
                                        "size": size,
                                        "url": "/projects/" + rel,
                                    })
                        def _nat(t):
                            out, num = [], ""
                            for ch in t:
                                if ch.isdigit():
                                    num += ch
                                else:
                                    if num:
                                        out.append((1, int(num), "")); num = ""
                                    out.append((0, -1, ch.lower()))
                            if num:
                                out.append((1, int(num), ""))
                            return out
                        # Frame2 must precede Frame10 — plain string sort
                        # would scatter the grid out of Flow's order.
                        assets.sort(key=lambda a: (a["kind"] != "image",
                                                   a["section"], _nat(a["name"])))
                        body = json.dumps({
                            "folder": folder,
                            "dest": base,
                            "count": len(assets),
                            "assets": assets,
                        }).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return

                if self.path.startswith("/api/config"):
                    try:
                        import lotus_config as _lc
                        _full = _lc.load()
                        cfg = _full["image"]
                        vcfg = _full.get("video", {})
                        parent = _lc.parent_folder_for()
                        body = json.dumps({
                            "brand": cfg.get("brand", "Techengine"),
                            "date_format": cfg.get("parent_format", "%m%d%Y"),
                            "parent_folder": os.path.basename(parent),
                            "parent_path": parent,
                            "projects_root": os.path.expanduser(cfg.get("projects_root", "~/LotusAgent/Projects")),
                            "multi_frame_sections": list(_lc.MULTI_FRAME_SECTIONS),
                            "single_item_slots": list(_lc.SINGLE_ITEM_SLOTS),
                            "frame_prefix": cfg.get("frame_prefix", "Frame"),
                            "frame_ext": cfg.get("frame_ext", ".png"),
                            "active_section": cfg.get("active_section", "Post1"),
                            "pipeline": cfg.get("pipeline", "playwright"),
                            # Video pipeline config for the Flow Video UI.
                            "video": {
                                "pipeline": vcfg.get("pipeline", "flow"),
                                "engines": ["flow", "grok"],
                                "default_aspect": vcfg.get("default_aspect", "9:16"),
                                "default_duration": vcfg.get("default_duration", "8s"),
                                "durations": ["4s", "6s", "8s", "10s"],
                                "aspects": ["9:16", "16:9"],
                            },
                        }).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500); self.send_header("Content-Type","application/json")
                        self.send_header("Content-Length", str(len(body))); self.end_headers()
                        self.wfile.write(body); return
                # JSON endpoint: today's parent + all sub-sections (Post1, Reel, ...)
                # for gallery pre-population. Returns every .png/.jpg under the
                # active parent folder, recursively.
                # History DB — lists every pipeline run + its frames so the
                # Gallery tab can group the output by pipeline name and time.
                # Settings — key/value store persisted in lotus_history.db.
                if self.path.startswith("/api/settings"):
                    try:
                        import lotus_history as _h
                        body = json.dumps({"settings": _h.all_settings()}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                # Audio-recorder status + file listing for the REC panel.
                if self.path.startswith("/api/recordings"):
                    try:
                        import lotus_recorder as _r
                        body = json.dumps({
                            "status":     _r.status(),
                            "recordings": _r.list_recordings(limit=100),
                        }).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                if self.path.startswith("/api/history"):
                    try:
                        import lotus_history as _h
                        projects_dir_now = _live_projects_root()
                        path = self.path
                        # /api/history/runs/<id> → frames for that run
                        if "/runs/" in path:
                            try:
                                run_id = int(path.rsplit("/", 1)[-1].split("?")[0])
                                frames = _h.frames_for_run(run_id)
                            except Exception:
                                frames = []
                            enriched = []
                            for f in frames:
                                fpath = f.get("path", "")
                                url = ""
                                if fpath and fpath.startswith(projects_dir_now):
                                    url = "/projects/" + os.path.relpath(
                                        fpath, projects_dir_now).replace(os.sep, "/")
                                f["url"] = url
                                enriched.append(f)
                            body = json.dumps({"frames": enriched}).encode()
                        else:
                            runs = _h.list_runs(limit=100)
                            body = json.dumps({"runs": runs,
                                               "stats": _h.stats()}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                # /api/pipelines/<id>/frames → saved frames for ANY pipeline,
                # including terminal (done/cancelled) ones that are no longer
                # in the live registry. The A2 overview opens these read-only.
                # Keyed by folder_name (the filesystem is the source of truth)
                # rather than a history run_id, which doesn't map to the
                # pipelines.db hex id. Must precede the generic /api/pipelines
                # prefix check below.
                if self.path.startswith("/api/pipelines/") and "/frames" in self.path:
                    try:
                        import lotus_pipelines_db as _pdb
                        projects_dir_now = _live_projects_root()
                        pid = self.path[len("/api/pipelines/"):]
                        pid = pid.split("/frames")[0].split("?")[0]
                        row = _pdb.get(pid)
                        frames = []
                        folder = (row or {}).get("folder_name")
                        if folder:
                            base = os.path.join(projects_dir_now, folder)
                            if os.path.isdir(base):
                                for r, _, files in os.walk(base):
                                    for fn in sorted(files):
                                        if not fn.lower().endswith(
                                                (".png", ".jpg", ".jpeg", ".webp")):
                                            continue
                                        fpath = os.path.join(r, fn)
                                        rel = os.path.relpath(
                                            fpath, projects_dir_now).replace(os.sep, "/")
                                        section = os.path.relpath(r, base).replace(os.sep, "/")
                                        if section == ".":
                                            section = ""
                                        frames.append({
                                            "name": fn,
                                            "section": section,
                                            "url": "/projects/" + rel,
                                        })
                        # Sort: sectioned frames first (Post1, Post2, …), then
                        # top-level single slots; natural (numeric-aware) order
                        # so Frame2 precedes Frame10 within each section.
                        def _natkey(s):
                            key, num = [], ""
                            for ch in s:
                                if ch.isdigit():
                                    num += ch
                                else:
                                    if num:
                                        key.append((1, int(num), "")); num = ""
                                    key.append((0, -1, ch.lower()))
                            if num:
                                key.append((1, int(num), ""))
                            return key
                        frames.sort(key=lambda f: (f["section"] == "",
                                                   _natkey(f["section"]),
                                                   _natkey(f["name"])))
                        body = json.dumps({
                            "pipeline": row,
                            "folder": folder or "",
                            "frames": frames,
                        }).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                if self.path.startswith("/api/pipelines"):
                    try:
                        import lotus_pipelines_db as _pdb
                        import lotus_prompts_db as _prdb
                        rows = _pdb.list_all()
                        # Enrich with prompt review-gate counts so the A2
                        # overview can show approved/pending/rejected at a
                        # glance without a second round-trip per card.
                        for r in rows:
                            pid = r.get("id")
                            r["prompt_counts"] = (
                                _prdb.count_by_status(pid) if pid
                                else {"pending": 0, "approved": 0, "rejected": 0}
                            )
                            r["source_basename"] = (
                                os.path.basename(r["source_md"])
                                if r.get("source_md") else ""
                            )
                        body = json.dumps({"pipelines": rows}).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                if self.path.startswith("/api/queue"):
                    try:
                        fn = getattr(self.server.lotus, "queue_snapshot_fn", None)
                        snap = fn() if callable(fn) else {"pipelines": []}
                        body = json.dumps(snap, default=str).encode()
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body); return
                    except Exception as e:
                        body = json.dumps({"error": str(e)}).encode()
                        self.send_response(500)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body); return
                if self.path.startswith("/api/today"):
                    try:
                        import lotus_config as _lc
                        parent = _lc.parent_folder_for()
                    except Exception:
                        parent = os.path.join(_live_projects_root(), datetime.now().strftime("%m%d%y"))
                    projects_dir_now = _live_projects_root()
                    parent_rel = os.path.relpath(parent, projects_dir_now)
                    imgs = []

                    def _natural(name):
                        # Frame2 before Frame10 — plain sorted() gives 1, 10, 11, 2.
                        return [int(t) if t.isdigit() else t.lower()
                                for t in re.split(r"(\d+)", name)]

                    def _collect(folder, section_prefix=""):
                        for root, _, files in os.walk(folder):
                            for f in sorted(files, key=_natural):
                                low = f.lower()
                                if low.endswith((".png", ".jpg", ".jpeg", ".webp")):
                                    full = os.path.join(root, f)
                                    rel = os.path.relpath(full, projects_dir_now)
                                    sec = os.path.relpath(os.path.dirname(full), folder)
                                    sec = "" if sec == "." else sec
                                    imgs.append({
                                        "name": f,
                                        "url": "/projects/" + rel.replace(os.sep, "/"),
                                        "size": os.path.getsize(full),
                                        "section": os.path.join(section_prefix, sec).rstrip(os.sep)
                                                   or "(root)",
                                    })

                    if os.path.isdir(parent):
                        _collect(parent)
                    # Multi-pipeline runs save to their own top-level folder
                    # (`<slug>_<id>_<MMDDYYYY>`, see Pipeline.folder_name), not
                    # under <brand><date>/ — so without this, today's view sat
                    # empty while a carousel was saving fine. Section is
                    # prefixed with the folder so each run groups separately.
                    today_suffix = "_" + datetime.now().strftime("%m%d%Y")
                    try:
                        siblings = sorted(os.listdir(projects_dir_now))
                    except OSError:
                        siblings = []
                    for name in siblings:
                        full_dir = os.path.join(projects_dir_now, name)
                        if (name.endswith(today_suffix)
                                and os.path.realpath(full_dir) != os.path.realpath(parent)
                                and os.path.isdir(full_dir)):
                            _collect(full_dir, section_prefix=name)
                    body = json.dumps({"folder": parent_rel, "images": imgs}).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                # WAV playback — serve with proper HTTP Range handling so
                # HTML5 <audio> can seek + enables the play button.
                if self.path.startswith("/recordings/") and \
                        self.path.lower().endswith((".wav", ".mp3", ".m4a", ".ogg")):
                    fs_path = self.translate_path(self.path)
                    ctype = "audio/wav" if fs_path.lower().endswith(".wav") \
                        else "audio/mpeg" if fs_path.lower().endswith(".mp3") \
                        else "audio/mp4" if fs_path.lower().endswith(".m4a") \
                        else "audio/ogg"
                    if self._serve_with_ranges(fs_path, ctype):
                        return
                # Video playback needs HTTP Range or <video> won't scrub —
                # and Safari/Electron won't even start without it. Same
                # helper the recordings path uses.
                if self.path.startswith("/projects/") and \
                        self.path.split("?", 1)[0].lower().endswith(
                            (".mp4", ".webm", ".mov")):
                    fs_path = self.translate_path(self.path.split("?", 1)[0])
                    low = fs_path.lower()
                    ctype = ("video/mp4" if low.endswith(".mp4")
                             else "video/webm" if low.endswith(".webm")
                             else "video/quicktime")
                    if self._serve_with_ranges(fs_path, ctype):
                        return
                # PNGs etc. need no-cache so a regenerated image (same path) reloads
                if any(self.path.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp")):
                    # Let parent serve, but inject no-cache header by wrapping
                    pass
                return super().do_GET()

            def end_headers(self):
                # Never cache the React HTML shell: its <script src> points at a
                # per-build hashed bundle (index-<hash>.js). If Electron/Chrome
                # caches the shell, after a rebuild it keeps requesting the OLD
                # hash — which 404s — and #root never mounts (blank window).
                # The hashed assets themselves are content-addressed, so they
                # stay cacheable. /projects/ images regenerate in place, so they
                # also must not cache.
                _p = self.path.split("?", 1)[0].lower()
                if self.path.startswith("/projects/") or _p.endswith(".html"):
                    self.send_header("Cache-Control", "no-store")
                origin = self.headers.get("Origin", "")
                if origin in self._ALLOWED_ORIGINS:
                    self.send_header("Access-Control-Allow-Origin", origin)
                    self.send_header("Vary", "Origin")
                tok = self._presented_token() if dashboard_self.require_token else ""
                if tok and not self._token_eq(self._cookie_token()):
                    self.send_header(
                        "Set-Cookie",
                        f"{self._COOKIE}={tok}; Path=/; HttpOnly; SameSite=Strict")
                super().end_headers()

            def log_message(self, format, *args):
                pass  # suppress access log

        try:
            # Threaded: a <video> streaming a long Range response, or one idle
            # browser connection, used to block every other request (the
            # dashboard went dark while an ad played). Handlers only read
            # shared state or go through the agent's own locks.
            ThreadingHTTPServer.daemon_threads = True
            server = ThreadingHTTPServer((self.bind, self.http_port), Handler)
        except OSError as e:
            # EADDRINUSE — see _run_ws. Fail loud rather than die silently in
            # this daemon thread (a stale/orphaned mother holds the port).
            self._running = False
            print(f"❌ HTTP/dashboard server could NOT bind http://{self.bind}:{self.http_port} — {e}\n"
                  f"   Another LOTUS mother is probably already running. "
                  f"Stop it (pkill -f 'lotus-mother') and relaunch.", flush=True)
            return
        # Make the DashboardServer reachable from inside Handler via
        # `self.server.lotus` — used by /api/queue to call the live
        # snapshot callback the agent registered on us.
        server.lotus = self  # type: ignore[attr-defined]
        # Publish follow-ups: refresh in-flight posts (free) and take due stats
        # checkpoints (paid, opt-in, capped) every 15 min. Only once the port is ours.
        try:
            import lotus_publish as _publish
            _publish.start_scheduler()
        except Exception as e:
            print(f"[publish] scheduler not started: {e}", flush=True)
        server.serve_forever()

    # ── Broadcast ────────────────────────────────────────────────────────

    def broadcast(self, data: dict) -> None:
        """Send `data` to every connected dashboard client."""
        # Snapshot pipeline state for reconnect replay
        if data.get("type") == "pipeline_state":
            self.last_pipeline_state = data
        elif data.get("type") == "pipeline_cancel":
            self.last_pipeline_state = None
        elif data.get("type") == "pipeline_list":
            self.last_pipeline_list = data

        if not self._running or not self.clients or not self._loop:
            return

        message = json.dumps(data)

        async def _send_all():
            dead = set()
            for client in self.clients:
                try:
                    await client.send(message)
                except Exception:
                    dead.add(client)
            self.clients -= dead

        # Schedule on the WS event loop from whatever thread called us.
        try:
            asyncio.run_coroutine_threadsafe(_send_all(), self._loop)
        except Exception:
            pass
