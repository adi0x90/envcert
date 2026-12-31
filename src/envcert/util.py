"""Stdlib-only utilities: hashing, JSON I/O, scrubbed environments, subprocess execution.

Network and process isolation rules are deliberately explicit:
- Local subprocess runs never claim network isolation.
- Parent environment variables (which may hold API keys or tokens) are never
  forwarded to candidate or verifier subprocesses: child environments start
  from a small allowlist.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

IGNORE_DIRS = (".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules")
IGNORE_NAMES = (".env", ".env.local", ".env.production", ".DS_Store")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_obj(obj: Any) -> str:
    return sha256_bytes(canonical_json(obj).encode("utf-8"))


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def should_ignore(name: str) -> bool:
    return (
        name in IGNORE_DIRS
        or name in IGNORE_NAMES
        or name.endswith(".pyc")
        or name.startswith(".env.")
    )


def tree_sha256(root: Path, exclude_top: set[str] | frozenset[str] = frozenset()) -> str:
    """Deterministic content hash of a directory tree (relative posix paths + file hashes)."""
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"directory not found for tree hash: {root}")
    entries: list[tuple[str, str]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = sorted(
            d for d in dirnames
            if not should_ignore(d) and not (not rel_dir.parts and d in exclude_top)
        )
        for fn in sorted(filenames):
            if should_ignore(fn):
                continue
            rel = (rel_dir / fn) if rel_dir.parts else Path(fn)
            if not rel_dir.parts and rel.parts[0] in exclude_top:
                continue
            p = Path(dirpath) / fn
            if p.is_symlink():
                entries.append((rel.as_posix(), "symlink:" + os.readlink(p)))
            else:
                entries.append((rel.as_posix(), sha256_file(p)))
    entries.sort(key=lambda item: item[0])
    return sha256_obj(entries)


def read_json(path: Path | str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_json(path: Path | str, obj: Any) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_after_iso(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(value: str) -> datetime:
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def safe_join(root: Path, rel: str) -> Path:
    """Resolve rel under root, refusing absolute escapes and '..' escapes (incl. symlink escape)."""
    if not rel or Path(rel).is_absolute():
        raise ValueError(f"expected relative path inside workspace, got {rel!r}")
    base = root.resolve()
    target = (base / rel).resolve()
    try:
        target.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"path escapes workspace root {base}: {rel}") from exc
    return target


def _ignore_copy(_dir: str, names: list[str]) -> list[str]:
    return [n for n in names if should_ignore(n)]


def copy_workspace(src: Path, dst: Path) -> None:
    shutil.copytree(
        src,
        dst,
        ignore=_ignore_copy,
        symlinks=False,
        dirs_exist_ok=True,
    )


def scrub_env(
    workspace: Path,
    home_dir: Path,
    tmp_dir: Path,
    pack_dir: Path | None = None,
    extra: dict[str, str] | None = None,
) -> dict[str, str]:
    """Minimal deterministic environment with no inherited secrets or tokens."""
    home_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home_dir.resolve()),
        "TMPDIR": str(tmp_dir.resolve()),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "PYTHONPATH": str(workspace.resolve()),
        "ENVCERT_WORKSPACE": str(workspace.resolve()),
    }
    if pack_dir is not None:
        env["ENVCERT_PACK_DIR"] = str(pack_dir.resolve())
    if extra:
        for k, v in extra.items():
            env[str(k)] = str(v)
    return env


@dataclass
class CmdResult:
    returncode: int | None
    timed_out: bool
    stdout: str
    stderr: str
    duration_s: float


def _tail(text: str | bytes | None, limit: int = 2000) -> str:
    if text is None:
        return ""
    if not isinstance(text, str):
        text = bytes(text).decode("utf-8", errors="replace")
    return text[-limit:]


def run_shell(
    cmd: str,
    cwd: Path,
    timeout_s: float,
    env: dict[str, str],
    tail_limit: int = 2000,
) -> CmdResult:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            cmd,
            shell=True,
            cwd=str(cwd),
            env=env,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        return CmdResult(
            returncode=proc.returncode,
            timed_out=False,
            stdout=_tail(proc.stdout, tail_limit),
            stderr=_tail(proc.stderr, tail_limit),
            duration_s=round(time.monotonic() - start, 4),
        )
    except subprocess.TimeoutExpired as exc:
        return CmdResult(
            returncode=None,
            timed_out=True,
            stdout=_tail(exc.stdout, tail_limit),
            stderr=_tail(exc.stderr, tail_limit) + f"\n[envcert] timed out after {timeout_s}s",
            duration_s=round(time.monotonic() - start, 4),
        )
    except OSError as exc:
        return CmdResult(
            returncode=None,
            timed_out=False,
            stdout="",
            stderr=f"OSError running command: {exc}",
            duration_s=round(time.monotonic() - start, 4),
        )


def run_argv(
    argv: list[str],
    cwd: Path | None = None,
    timeout_s: float = 120.0,
    env: dict[str, str] | None = None,
) -> CmdResult:
    start = time.monotonic()
    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd) if cwd is not None else None,
            env=env,
            capture_output=True,
            timeout=timeout_s,
            check=False,
        )
        return CmdResult(
            returncode=proc.returncode,
            timed_out=False,
            stdout=_tail(proc.stdout, 4000),
            stderr=_tail(proc.stderr, 4000),
            duration_s=round(time.monotonic() - start, 4),
        )
    except subprocess.TimeoutExpired as exc:
        return CmdResult(None, True, _tail(exc.stdout, 1000), _tail(exc.stderr, 1000), round(time.monotonic() - start, 4))
    except OSError as exc:
        return CmdResult(None, False, "", f"OSError running {argv[0]}: {exc}", round(time.monotonic() - start, 4))


def docker_available() -> tuple[bool, str]:
    if shutil.which("docker") is None:
        return False, "docker binary not found on PATH"
    res = run_argv(["docker", "version", "--format", "{{.Server.Version}}"], timeout_s=15)
    if res.returncode != 0:
        detail = (res.stderr or res.stdout).strip()[:300]
        return False, f"docker daemon unavailable ({detail or 'docker info failed'})"
    return True, res.stdout.strip()
