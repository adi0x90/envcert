"""One tool-free OMP completion per confirmation. Keep the key out of OMP and Docker."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from http.client import HTTPSConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
from threading import Thread

from ..review.omp import sensitive

MODEL = "moonshotai/kimi-k3.2-flash"
CONFIG = dict(provider="openrouter", model=MODEL)


def _complete(key, messages):
    request = dict(model=MODEL, messages=messages, max_tokens=3072, temperature=0,
                   reasoning={"effort": "low", "exclude": True},
                   provider=dict(only=["modal"], zdr=True, data_collection="deny", allow_fallbacks=False,
                                 max_price=dict(prompt=0.30, completion=1.20, request=0)))
    conn = HTTPSConnection("openrouter.ai", timeout=120)
    try:
        conn.request("POST", "/api/v1/chat/completions", json.dumps(request).encode(),
                     {"Content-Type": "application/json", "Authorization": "Bearer " + key})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError(f"OpenRouter HTTP {response.status}. Check access, credit and eligible Modal routing.")
        doc = json.loads(response.read(256 * 1024))
    finally:
        conn.close()
    if doc.get("model") != MODEL or doc["choices"][0]["finish_reason"] != "stop":
        raise ValueError("OpenRouter returned a different model or incomplete output. No tests ran.")
    usage = doc.get("usage", {})
    return doc["choices"][0]["message"]["content"], {
        k: usage[k] for k in ("prompt_tokens", "completion_tokens", "cost") if type(usage.get(k)) in (float, int)
    }


@contextmanager
def session(key, system, user):
    """Accept only the exact OMP prompt, discarding workstation metadata and denying retries."""
    if not key:
        raise ValueError("Start the dashboard with OPENROUTER_API_KEY set.")
    if len((system + user).encode()) > 18000:
        raise ValueError("This review exceeds the OpenRouter prompt budget. Use a local model.")
    if sensitive(user, key):
        raise ValueError("The prompt appears to contain credentials. Use a local model.")
    token = secrets.token_hex(24)
    receipt = {}

    class Handler(BaseHTTPRequestHandler):
        timeout = 5

        def handle(self):
            # OMP cancels provider discovery probes once it has a match.
            with suppress(BrokenPipeError, ConnectionResetError):
                super().handle()

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path == "/v1/models":
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": MODEL, "object": "model"}]}).encode())
            else:
                self.send_error(404)

        def do_POST(self):
            if (self.path != "/v1/chat/completions" or receipt or self.headers.get("Origin")
                    or self.headers.get("Authorization") != "Bearer " + token):
                return self.send_error(403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 100000:
                    return self.send_error(400)
                body = json.loads(self.rfile.read(size))
                first, last = body["messages"]
                prompt = last["content"][-1]["text"]
                if (body["model"] != MODEL or body.get("tools") or first["role"] != "system"
                        or not first["content"].startswith(system) or last["role"] != "user" or prompt != user):
                    return self.send_error(400)
                receipt["error"] = "OpenRouter did not complete the request. Check usage before retrying."
                content, usage = _complete(key, [dict(role="system", content=first["content"][:len(system)]),
                                                 dict(role="user", content=prompt)])
                if not isinstance(content, str) or not content or sensitive(content, key):
                    return self.send_error(400)
                receipt.update(usage=usage)
                del receipt["error"]
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for delta in (dict(role="assistant", content=content), {}):
                    chunk = dict(id="envcert", model=MODEL, object="chat.completion.chunk",
                                 choices=[dict(index=0, delta=delta, finish_reason=None if delta else "stop")])
                    self.wfile.write(b"data: " + json.dumps(chunk).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
            except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, HTTPException) as exc:
                if type(exc) is ValueError and str(exc).startswith("OpenRouter "):
                    receipt["error"] = str(exc)
                self.send_error(400)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, args=(0.1,), daemon=True)
        worker.start()
        try:
            yield server.server_port, token, receipt
        finally:
            server.shutdown()
            worker.join()
