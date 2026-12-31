"""Pack-local isolated candidate execution for envcert recipe verifiers (stdlib only).

Trust boundary design:
- Parent process (grader) owns expected answers and oracle logic. Expected answers are NEVER
  sent to the candidate process.
- Candidate code executes only inside a separate child Python process started with `-I`
  (isolated mode: ignores PYTHONPATH and user site-packages).
- Candidate fd 1 (stdout) and fd 2 (stderr) are redirected to os.devnull inside the worker BEFORE
  candidate code is imported. The worker writes its protocol JSON lines to a dup'd original
  stdout fd (`proto`). Non-JSON lines, duplicate indices, missing indices, non-zero worker exits,
  or worker timeouts are all rejected as CandidateRunError (caller treats as VIOLATED, never HOLDS).
- Worker pre-binds json.loads/json.dumps/bytes.fromhex before importing candidate so monkeypatching
  builtins or `json` inside candidate cannot alter result transport. `os._exit(0)` / `sys.exit(0)`
  by candidate cannot produce a valid complete result set, so they cannot forge HOLDS.
- In Docker worker mode, the worker container mounts ONLY the candidate workspace read-only at
  /work with `--network none`, `--read-only` rootfs, dropped capabilities and NO pack mount.
  The pack directory stays on the host in the grader process.

Residual local-mode boundary (documented in SPEC.md): on `runner=local` a determined malicious
process running under the same OS UID could still attempt OS-level tricks (scanning /proc or
permitted ptrace peers). Use `--strict-containment` with `--runner docker` for container boundary.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

Outcome = tuple[str, Any]


class CandidateRunError(Exception):
    """Candidate worker crashed, exited abnormally, timed out, or broke protocol (counts as VIOLATED)."""


class IsolationUnavailable(Exception):
    """Requested worker isolation backend (e.g. docker) is unavailable (counts as UNKNOWN)."""


_WORKER_CODE = r"""
import importlib.util
import json as _json
import os
import sys

_loads = _json.loads
_dumps = _json.dumps
_fromhex = bytes.fromhex
_TYPE_TAG = "__envcert_bytes_hex__"


def _decode(v):
    if isinstance(v, dict):
        if set(v.keys()) == {_TYPE_TAG} and isinstance(v[_TYPE_TAG], str):
            return _fromhex(v[_TYPE_TAG])
        return {k: _decode(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_decode(x) for x in v]
    return v


def _encode(v):
    if isinstance(v, (bytes, bytearray)):
        return {_TYPE_TAG: bytes(v).hex()}
    if isinstance(v, (list, tuple)):
        return [_encode(x) for x in v]
    if isinstance(v, dict):
        return {str(k): _encode(val) for k, val in v.items()}
    return v


def _emit(out, obj):
    out.write(_dumps(obj, ensure_ascii=True, default=str) + "\n")
    out.flush()


def main():
    payload = _loads(sys.stdin.read())
    proto_fd = os.dup(1)
    out = os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1, closefd=True)
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, 1)
            os.dup2(devnull, 2)
        finally:
            os.close(devnull)
    except OSError:
        pass
    try:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
        sys.stderr = sys.stdout
    except Exception:
        pass

    raw_inputs = payload["inputs"]
    n = len(raw_inputs)
    inputs = _decode(raw_inputs)
    target = payload["target"]
    fn_name = payload["func"]
    ws = payload.get("ws")
    if ws:
        sys.path.insert(0, ws)

    fn = None
    load_err = None
    try:
        spec = importlib.util.spec_from_file_location("_envcert_isolated_candidate", target)
        if spec is None or spec.loader is None:
            load_err = "could not build module spec"
        else:
            mod = importlib.util.module_from_spec(spec)
            sys.modules[spec.name] = mod
            spec.loader.exec_module(mod)
            cand = getattr(mod, fn_name, None)
            if callable(cand):
                fn = cand
            else:
                load_err = "target attribute missing or not callable"
    except BaseException as exc:
        load_err = type(exc).__name__ + ": " + str(exc)[:160]

    for i in range(n):
        if fn is None:
            _emit(out, {"i": i, "kind": "exception", "value": "load_failure: " + str(load_err)})
            continue
        try:
            val = fn(*inputs[i])
            ev = _encode(val)
            try:
                _dumps(ev)
            except Exception:
                _emit(out, {"i": i, "kind": "exception", "value": "unserializable return value"})
                continue
            _emit(out, {"i": i, "kind": "return", "value": ev})
        except ValueError as exc:
            _emit(out, {"i": i, "kind": "value_error", "value": str(exc)[:160]})
        except SystemExit as exc:
            _emit(out, {"i": i, "kind": "system_exit", "value": str(exc.code)[:80]})
        except BaseException as exc:
            _emit(out, {"i": i, "kind": "exception", "value": type(exc).__name__ + ": " + str(exc)[:160]})

    out.flush()
    os._exit(0)


main()
"""


def _encode(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray)):
        return {"__envcert_bytes_hex__": bytes(value).hex()}
    if isinstance(value, (list, tuple)):
        return [_encode(x) for x in value]
    if isinstance(value, dict):
        return {str(k): _encode(v) for k, v in value.items()}
    return value


def _decode_parent(v: Any) -> Any:
    if isinstance(v, dict):
        if set(v.keys()) == {"__envcert_bytes_hex__"} and isinstance(v["__envcert_bytes_hex__"], str):
            return bytes.fromhex(v["__envcert_bytes_hex__"])
        return {k: _decode_parent(val) for k, val in v.items()}
    if isinstance(v, list):
        return [_decode_parent(x) for x in v]
    return v


def _docker_ok() -> bool:
    found = False
    for part in os.environ.get("PATH", "").split(os.pathsep):
        cand = Path(part) / "docker"
        if cand.is_file() and os.access(cand, os.X_OK):
            found = True
            break
    if not found:
        return False
    try:
        p = subprocess.run(["docker", "version", "--format", "{{.Server.Version}}"], capture_output=True, timeout=15)
        return p.returncode == 0
    except Exception:
        return False


def _parse_outcomes(raw: bytes, n: int) -> list[Outcome]:
    text = raw.decode("utf-8", errors="replace")
    lines = [line for line in text.splitlines() if line.strip()]
    slots: list[Any] = [None] * n
    seen: set[int] = set()
    for line in lines:
        try:
            obj = json.loads(line)
        except Exception as exc:
            raise CandidateRunError(f"non-JSON or forged output on protocol channel: {line[:80]!r} ({exc})") from exc
        if not isinstance(obj, dict) or not isinstance(obj.get("i"), int) or not isinstance(obj.get("kind"), str):
            raise CandidateRunError(f"malformed protocol object: {line[:80]!r}")
        idx = obj["i"]
        if idx < 0 or idx >= n or idx in seen:
            raise CandidateRunError(f"duplicate or out-of-range case index {idx} on protocol channel")
        seen.add(idx)
        slots[idx] = obj
    if len(seen) != n:
        raise CandidateRunError(f"incomplete results: received {len(seen)} of {n} case outcomes (candidate exited early?)")
    out: list[Outcome] = []
    for obj in slots:
        k = obj["kind"]
        v = obj.get("value")
        if k == "return":
            out.append(("return", _decode_parent(v)))
        elif k == "value_error":
            out.append(("value_error", v))
        elif k == "system_exit":
            out.append(("exit", str(v)))
        else:
            out.append(("exception", str(v)))
    return out


def run_cases(
    inputs: list[list],
    target_file: str,
    func_name: str,
    timeout_s: float | None = None,
) -> list[Outcome]:
    """Execute candidate func(*args) for each args list in an isolated child process/container."""
    if not inputs:
        return []
    t_s = float(timeout_s) if timeout_s else float(os.environ.get("ENVCERT_BATCH_TIMEOUT_S", "18"))
    worker_mode = os.environ.get("ENVCERT_WORKER_RUNNER", "local")
    ws_path = str(Path(os.environ.get("ENVCERT_WORKSPACE", ".")).resolve())
    enc_inputs = _encode(inputs)

    if worker_mode == "docker":
        if not _docker_ok():
            raise IsolationUnavailable("docker worker backend requested for held-out workers but docker is unavailable")
        image = os.environ.get("ENVCERT_WORKER_IMAGE") or "python:3.12-slim"
        worker_py = os.environ.get("ENVCERT_WORKER_PYTHON", "python3")
        name = "envcert-w-" + uuid.uuid4().hex[:12]
        payload = {
            "target": "/work/" + target_file.replace("\\", "/"),
            "ws": "/work",
            "func": func_name,
            "inputs": enc_inputs,
        }
        argv = [
            "docker", "run", "--rm", "-i",
            "--name", name,
            "--network", "none",
            "--read-only",
            "--tmpfs", "/tmp:rw,size=64m",
            "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges",
            "--pids-limit", "128",
            "-e", "PYTHONDONTWRITEBYTECODE=1",
            "-e", "PYTHONHASHSEED=0",
            "-v", f"{ws_path}:/work:ro",
            "-w", "/work",
            image, worker_py, "-I", "-c", _WORKER_CODE,
        ]
        try:
            proc = subprocess.run(argv, input=json.dumps(payload).encode("utf-8"), capture_output=True, timeout=t_s, check=False)
        except subprocess.TimeoutExpired:
            subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=15)
            raise CandidateRunError(f"candidate worker container timed out after {t_s:.1f}s (non-termination)")
        if proc.returncode != 0:
            tail = (proc.stderr or b"").decode("utf-8", errors="replace")[-200:]
            raise CandidateRunError(f"candidate worker container exited with {proc.returncode} ({tail})")
        return _parse_outcomes(proc.stdout, len(inputs))

    target_path = str((Path(ws_path) / target_file).resolve())
    payload = {"target": target_path, "ws": ws_path, "func": func_name, "inputs": enc_inputs}
    worker_env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
    }
    proc = subprocess.Popen(
        [sys.executable, "-I", "-c", _WORKER_CODE],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=worker_env,
        start_new_session=True,
    )
    try:
        out_b, _err_b = proc.communicate(input=json.dumps(payload).encode("utf-8"), timeout=t_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.communicate(timeout=3)
        except Exception:
            pass
        raise CandidateRunError(f"candidate worker timed out after {t_s:.1f}s (non-termination on input batch)")
    if proc.returncode != 0:
        raise CandidateRunError(f"candidate worker exited abnormally with code {proc.returncode} (possible os._exit or signal)")
    return _parse_outcomes(out_b, len(inputs))
