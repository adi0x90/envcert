"""Optional macOS smoke. Real OMP, isolated home, dummy key and a loopback SSE provider."""
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from envcert.review import omp

payload = json.loads(Path(__file__).with_name("response.json").read_text())
body = json.dumps(payload)
calls = []


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"object":"list","data":[{"id":"gpt-5-mini","object":"model"}]}')

    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        assert self.path == "/v1/responses" and request["model"] == "gpt-5-mini"
        assert "test 49 dollars" in json.dumps(request) and not request.get("tools")
        calls.append(request)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()

        def emit(event, **fields):
            data = dict(type=event, **fields)
            self.wfile.write(f"event: {event}\ndata: {json.dumps(data)}\n\n".encode())

        part = dict(type="output_text", text=body, annotations=[])
        msg = dict(id="msg_1", role="assistant", type="message", content=[part], status="completed")
        response = dict(id="resp_1", object="response", model=request["model"], status="completed",
                        output=[msg], usage=dict(input_tokens=2, output_tokens=1, total_tokens=3))
        emit("response.created", response=dict(response, output=[], status="in_progress"))
        emit("response.output_item.added", output_index=0, item=dict(msg, content=[], status="in_progress"))
        emit("response.content_part.added", output_index=0, content_index=0, item_id="msg_1", part=dict(part, text=""))
        emit("response.output_text.delta", output_index=0, content_index=0, item_id="msg_1", delta=body)
        emit("response.output_text.done", output_index=0, content_index=0, item_id="msg_1", text=body)
        emit("response.output_item.done", output_index=0, item=msg)
        emit("response.completed", response=response)


server = HTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
real_run = subprocess.run


def isolated(argv, **kwargs):
    home = Path(kwargs["cwd"])
    folder = home / ".omp" / "agent"
    folder.mkdir(parents=True)
    (folder / "models.yml").write_text(f"""providers:
  openai:
    baseUrl: http://127.0.0.1:{server.server_port}/v1
""")
    policy = f"""(version 1)
(allow default)
(deny file-read* file-write* (subpath "/Users"))
(deny network*)
(allow network-outbound (remote tcp "localhost:{server.server_port}"))
"""
    kwargs["timeout"] = 18
    return real_run(["/usr/bin/sandbox-exec", "-p", policy, *argv], **kwargs)


with patch.dict(os.environ, {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "OPENAI_API_KEY": "sk-offline-placeholder"}, clear=True):
    with patch.object(omp.subprocess, "run", isolated):
        answer = omp.generate({"title": "Shipping threshold", "gaps": ["test 49 dollars"]}, "openai/gpt-5-mini")
        assert answer == payload
        assert len(calls) == 1 and not calls[0].get("tools")
        print("PASS · real OMP · one local generation request · no tools · fixture parsed")
