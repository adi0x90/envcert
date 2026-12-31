"""Loopback-only, single-user dashboard. Only operator-configured local tools for historical reviews."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import sys
from threading import Lock
from urllib.parse import urlsplit

from ..review.sandbox import IMAGE
from ..review_report import _CSS, render_html
from . import access, actions, local_omp, openrouter, test_pr
from .evidence import presentation
from .github import MAX_BYTES
from .history import History, project_info
from .store import Store

STATIC = Path(__file__).with_name("static")
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/style.css": ("style.css", "text/css")}
REPORT_STYLE = base64.b64encode(hashlib.sha256(_CSS.encode()).digest()).decode()
DEFAULT_DB = Path.home() / ".local/share/envcert/dashboard.sqlite3"


def add_parser(sub):
    p = sub.add_parser("dashboard", help="Serve the persistent local PR review dashboard")
    p.add_argument("operation", nargs="?", default="serve", choices=["serve", "pair", "revoke"],
                   help="Serve a dashboard, issue a one-time code or revoke all workspace access")
    storage = p.add_mutually_exclusive_group()
    storage.add_argument("--db", type=Path, help="SQLite database path")
    storage.add_argument("--workspace", help="Separate named workspace under the local EnvCert data directory")
    p.add_argument("--viewer", action="store_true", help="Pair for read-only access to saved reviews")
    p.add_argument("--repository", help="Limit a viewer code to one connected owner/repository")
    p.add_argument("--history-projects", type=Path, help="Trusted operator-configured project profile directory")
    p.add_argument("--port", type=int, default=8791)
    p.add_argument("--history-image", default=IMAGE, help="Trusted local Docker image for historical PR reviews")
    model = p.add_mutually_exclusive_group()
    model.add_argument("--history-openrouter-model", choices=[openrouter.MODEL],
                       help="Enable per-review paid OpenRouter opt-in with OPENROUTER_API_KEY")
    model.add_argument("--history-omp-model", help="Opt in to local OMP using this model ID on a trusted loopback server")
    p.add_argument("--history-omp-port", type=int, default=8792, help="Local OpenAI-compatible model port")
    p.add_argument("--sample", type=Path, help="Seed an isolated workspace from the offline shipping review.json")


class Server(ThreadingHTTPServer):
    def __init__(self, port, store, history_image=IMAGE, omp_config=None, key=None, projects=None, workspace="Default"):
        self.history = History(store, history_image, omp_config, key, projects=projects)
        self.workspace = workspace
        self.access = access.Access(store)
        self.store = store
        self.secret = secrets.token_bytes()
        self.changes = Lock()
        super().__init__(("127.0.0.1", port), Handler)
        self.host = f"127.0.0.1:{self.server_port}"
        self.url = "http://" + self.host


class Handler(BaseHTTPRequestHandler):
    server: Server
    timeout = 20

    def log_message(self, *args):
        pass

    def _send(self, body, content_type="application/json", status=200, *, frame=False, download=False, cookie=None):
        if isinstance(body, dict):
            body = json.dumps(body, ensure_ascii=True, allow_nan=False).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type + "; charset=utf-8")
        if cookie:
            nonce, value = cookie
            age = access.SESSION_SECONDS if value else 0
            self.send_header("Set-Cookie", f"{access.cookie_name(nonce)}={value}; HttpOnly; SameSite=Strict; "
                                           f"Path=/api/; Max-Age={age}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        if frame:
            policy = "sandbox; default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'self'"
        else:
            policy = ("default-src 'none'; connect-src 'self'; script-src 'self'; "
                      f"style-src 'self' 'sha256-{REPORT_STYLE}'; "
                      "img-src 'self'; frame-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        self.send_header("Content-Security-Policy", policy)
        if download:
            self.send_header("Content-Disposition", 'attachment; filename="envcert-variables.json"')
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _input(self, limit):
        size = int(self.headers.get("Content-Length", "-1"))
        if not 1 <= size <= limit or self.headers.get("Transfer-Encoding"):
            raise OverflowError
        data = json.loads(self.rfile.read(size))
        if not isinstance(data, dict):
            raise ValueError("Expected a JSON object.")
        return data

    def _dispatch(self, post):
        origin = self.headers.get("Origin")
        # A link from another site may open the static shell. Only the shell's
        # own same-origin requests may reach the local data from a browser.
        opening = not post and self.path == "/" and self.headers.get("Sec-Fetch-Mode") == "navigate"
        if (self.headers.get("Host") != self.server.host or (origin and origin != self.server.url)
                or (self.headers.get("Sec-Fetch-Site") == "cross-site" and not opening)
                or (post and (origin != self.server.url or self.headers.get("X-EnvCert") != "dashboard"
                              or self.headers.get_content_type() != "application/json"))):
            return self._send({"error": "Only local dashboard requests are accepted."}, status=403)
        path = urlsplit(self.path).path
        store = self.server.store
        if not post:
            if path == "/favicon.ico":
                return self._send(b"", status=204)
            if path in ASSETS:
                filename, mime = ASSETS[path]
                return self._send((STATIC / filename).read_bytes(), mime)
        if post and path == "/api/pair":
            data = self._input(256)
            pair = self.server.access.pair(data.get("code"))
            if not pair:
                return self._send({"error": "Invalid or expired pairing code. Request a fresh code."}, status=401)
            return self._send({"nonce": pair[0]}, cookie=pair)
        logout = post and path == "/api/logout"
        session = self.server.access.authenticate(self.headers, logout)
        if not session:
            return self._send({"error": "Pair this tab to access the workspace."}, status=401)
        if logout:
            return self._send({"locked": True}, cookie=(self.headers["X-EnvCert-Tab"], ""))
        if not post and path == "/api/session":
            return self._send(dict(session, workspace=self.server.workspace))
        scope = session["repo"]
        if session["role"] != "operator" and (post or not re.fullmatch(
                r"/api/(state|runs/[0-9]{1,16}(/report|/view)?)", path)):
            return self._send({"error": "This session can only read saved reviews."}, status=403)
        if not post:
            if match := re.fullmatch(r"/api/repos/([0-9]{1,16})/project", path):
                name = store.target(int(match[1]))[0]
                return self._send({"project": project_info(self.server.history.projects, name)})
            if path == "/api/history":
                return self._send(self.server.history.status())
            if path == "/api/state":
                return self._send(store.state(scope))
            if match := re.fullmatch(r"/api/repos/([0-9]{1,16})/actions", path):
                return self._send(actions.status(store, int(match[1]), self.server.secret))
            if match := re.fullmatch(r"/api/runs/([0-9]{1,16})(/report|/view)?", path):
                doc = store.run(int(match[1]), scope)
                if match[2] == "/view":
                    doc = presentation(doc)
                if match[2] == "/report":
                    return self._send(render_html(doc), "text/html", frame=True)
                return self._send(doc)
            if match := re.fullmatch(r"/api/repos/([0-9]{1,16})/export", path):
                return self._send(store.export(int(match[1])), download=True)
        else:
            data = self._input(MAX_BYTES + 128)
            match = re.fullmatch(r"/api/repos/([0-9]{1,16})/prs/([0-9]{1,10})/runs/([0-9]{1,16})/tests/(preview|create)", path)
            if match:
                creating = match[4] == "create"
                fields = {"name", "selected"} | ({"confirm", "expires", "token"} if creating else set())
                if set(data) != fields:
                    raise ValueError("Use the selection and confirmation shown in the dashboard.")
                proposal = test_pr.Proposal(store, int(match[1]), int(match[2]), int(match[3]), data,
                                             projects=self.server.history.projects)
                with self.server.changes:
                    result = (proposal.create(self.server.secret, data) if creating
                              else proposal.preview(self.server.secret))
                return self._send(result)
            if match := re.fullmatch(r"/api/repos/([0-9]{1,16})/prs/([0-9]{1,10})/review", path):
                return self._send(self.server.history.start(int(match[1]), int(match[2]), data), status=202)
            if path == "/api/connect":
                rid, message = store.connect(data.get("name"), data.get("local", False))
            elif match := re.fullmatch(r"/api/repos/([0-9]{1,16})/actions/(install|merge|apply|omp-on|omp-off)", path):
                with self.server.changes:
                    result = actions.execute(store, int(match[1]), self.server.secret, match[2], data)
                return self._send(result)
            elif match := re.fullmatch(r"/api/repos/([0-9]{1,16})/(sync|settings|import|older)", path):
                rid = int(match[1])
                if match[2] == "settings":
                    with self.server.changes:
                        message = store.settings(rid, data)
                elif match[2] == "import":
                    message = store.ingest(rid, data.get("report"))
                else:
                    rid, message = store.sync(rid, older=match[2] == "older")
            else:
                raise LookupError
            return self._send({"repo_id": rid, "message": message})
        raise LookupError

    def do_GET(self):
        try:
            self._dispatch(self.command == "POST")
        except OverflowError:
            self._send({"error": "Invalid or oversized request body."}, status=413)
        except LookupError:
            self._send({"error": "Not found."}, status=404)
        except (ValueError, RecursionError) as exc:
            self._send({"error": str(exc)[:300]}, status=400)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            self._send({"error": "Unable to complete the request. Check the local data and retry."}, status=500)

    do_POST = do_GET


def serve(args):
    if args.workspace is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", args.workspace):
        raise ValueError("Use letters, numbers, underscores or hyphens in a workspace name.")
    db = args.db or (DEFAULT_DB.parent / "workspaces" / args.workspace.lower() / "dashboard.sqlite3"
                     if args.workspace else DEFAULT_DB)
    if args.operation != "serve" and not db.expanduser().is_file():
        raise ValueError("Start this workspace before managing access.")
    if args.operation != "pair" and (args.viewer or args.repository is not None):
        raise ValueError("Use --viewer and --repository with dashboard pair.")
    store = Store(db)
    if args.operation == "revoke":
        access.revoke(store)
        print("Revoked all sessions and unused codes in this workspace.")
        return 0
    if args.operation == "pair":
        print(access.issue(store, args.viewer, args.repository))
        return 0
    if args.sample:
        store.seed(args.sample)
    config = local_omp.configuration(args.history_omp_model, args.history_omp_port)
    key = os.environ.pop("OPENROUTER_API_KEY", None)
    if args.history_openrouter_model:
        if not key:
            raise ValueError("Set OPENROUTER_API_KEY before enabling OpenRouter.")
        config = openrouter.CONFIG
    workspace = args.workspace or (db.stem if args.db else "Default")
    with Server(args.port, store, args.history_image, config, key if args.history_openrouter_model else None,
                projects=args.history_projects, workspace=workspace) as server:
        print(f"EnvCert dashboard  {server.url}/    Database  {store.path.resolve()}", flush=True)
        if sys.stdout.isatty():
            print("One-time operator code (5 minutes)", access.issue(store), flush=True)
        else:
            print("Run envcert dashboard pair with the same workspace or database to unlock.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0
