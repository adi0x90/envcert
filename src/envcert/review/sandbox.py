"""One isolated process per measurement. No local fallback, checkout or credentials."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import threading
import uuid

from ..runner import build_docker_command
from .source import stage

IMAGE = "python:3.12-slim"


def run(source: dict, request: dict, image: str) -> dict:
    with tempfile.TemporaryDirectory(prefix="envcert-review-") as tmp:
        root = Path(tmp) / "work"
        root.mkdir(mode=0o755)
        stage(source, root)
        name = "envcert-" + uuid.uuid4().hex
        driver = Path(__file__).with_name("worker.py").read_text(encoding="utf-8")
        argv = build_docker_command("exec python3 -I -B -c " + shlex.quote(driver), image, root, None, "", "")
        argv[2:2] = ["-i", "--name", name, "--pull=never", "--user=65534:65534",
                     "--memory=384m", "--cpus=1", "--log-driver=none"]
        # Discard arbitrary logs. Bound protocol bytes even for an infinite writer.
        env = {k: os.environ[k] for k in ("HOME", "PATH", "DOCKER_HOST", "DOCKER_CONTEXT") if k in os.environ}
        with subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, env=env) as proc:
            timeout = threading.Timer(20, proc.kill)
            timeout.start()
            try:
                proc.stdin.write(json.dumps(request).encode())
                proc.stdin.close()
                raw = proc.stdout.read(256_001)
                if len(raw) > 256_000 or proc.wait() != 0:
                    raise ValueError("Test container failed, timed out or exceeded the output limit. Check Docker and image.")
                return parse(raw, request)
            finally:
                timeout.cancel()
                if proc.poll() is None:
                    proc.kill()
                if proc.wait() < 0:
                    subprocess.run(["docker", "rm", "-f", name], env=env, capture_output=True, timeout=10)


def parse(raw: bytes, request: dict) -> dict:
    rows = json.loads(raw)
    if not isinstance(rows, dict) or len(rows) > 2000:
        raise ValueError("Expected a test result object with at most 2,000 outcomes.")
    if "probe" in request:
        return {k: v for k, v in rows.items()
                if k in map(str, request["probe"][2]) and isinstance(v, str) and len(v) <= 80}
    if not rows or not all(isinstance(row, list) and len(row) == 2
                           and row[0] in ("pass", "fail", "skip", "error")
                           and isinstance(row[1], str) for row in rows.values()):
        raise ValueError("Invalid or missing test results")
    return rows
