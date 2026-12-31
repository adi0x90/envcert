"""Verifier command execution for `local` and `docker` runners.

Exit-code mapping for verifier commands (default violated_exit_codes=(1,)):
  exit 0                        -> HOLDS     (the verifier accepts the candidate)
  exit in violated_exit_codes   -> VIOLATED   (the verifier rejected the candidate)
  other non-zero (2, 126, 127...) -> UNKNOWN  (runner/usage/collection error, NOT a rejection)
  timeout / OS error            -> UNKNOWN    (unmeasured)
Default (1,) matches Python assert scripts, pytest failures, and `semgrep --error`, while
preventing a missing command (127) or pytest usage/collection error (2-5) counting as a kill.

Containment honesty:
  - `local` never claims network isolation. If `require_network_isolation=True`
    with `local`, the command is NOT run and the result is UNKNOWN with
    `error_kind="containment_unavailable"`.
  - `docker` runs with `--network none`, read-only mounts, `--cap-drop ALL` and
    `no-new-privileges`. If Docker is unavailable, it NEVER falls back to local:
    it returns UNKNOWN with `error_kind="containment_unavailable"` without running
    the command anywhere.
"""

from __future__ import annotations

import shlex
import shutil
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .stats import HOLDS, UNKNOWN, VIOLATED
from .util import copy_workspace, docker_available, run_argv, run_shell, scrub_env


@dataclass
class RunnerConfig:
    runner: str = "local"  # "local" | "docker"
    image: str = "python:3.12-slim"
    timeout_s: float = 20.0
    pack_dir: Path | None = None
    target_file: str = "target.py"
    func_name: str = ""
    require_network_isolation: bool = False
    extra_env: dict[str, str] = field(default_factory=dict)
    violated_exit_codes: tuple[int, ...] = (1,)


def format_command(cmd: str, workspace: str, pack: str, python_bin: str | None = None) -> str:
    """Replace {workspace}, {pack} and optional {python} tokens so shell/awk braces stay untouched."""
    out = cmd.replace("{workspace}", workspace).replace("{pack}", pack)
    if python_bin is not None:
        out = out.replace("{python}", shlex.quote(python_bin))
    return out


def build_docker_command(
    cmd: str,
    image: str,
    work_host: Path,
    pack_host: Path | None,
    target_file: str,
    func_name: str,
    seed: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> list[str]:
    """Build network-less, read-only docker run argv (pure function, unit-testable)."""
    argv = [
        "docker", "run", "--rm",
        "--network", "none",
        "--read-only",
        "--tmpfs", "/tmp:rw,size=128m",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--pids-limit", "256",
        "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-e", "HOME=/tmp",
        "-e", "PYTEST_ADDOPTS=-p no:cacheprovider",
        "-e", "TMPDIR=/tmp",
        "-e", "ENVCERT_WORKSPACE=/work",
        "-e", f"ENVCERT_TARGET_FILE={target_file}",
        "-e", f"ENVCERT_FUNC_NAME={func_name}",
    ]
    if seed is not None:
        argv.extend(["-e", f"ENVCERT_SEED={seed}"])
    for k, v in (extra_env or {}).items():
        if k != "ENVCERT_SEED":
            argv.extend(["-e", f"{k}={v}"])
    if pack_host is not None:
        argv.extend(["-v", f"{pack_host.resolve()}:/pack:ro", "-e", "ENVCERT_PACK_DIR=/pack"])
    argv.extend(["-v", f"{work_host.resolve()}:/work:ro", "-w", "/work", image, "sh", "-c", cmd])
    return argv


def run_verifier(
    cmd: str | None,
    workspace_src: Path,
    cfg: RunnerConfig,
    cwd_outside: bool = False,
    prepare: Callable[[Path], None] | None = None,
    host_grader: bool = False,
) -> dict[str, Any]:
    """Execute a verifier command against a fresh copy of workspace_src.

    `prepare` (if given) runs inside the fresh staged copy after copy_workspace
    and before execution (used to write candidate source or stage frozen tests).

    If cwd_outside is True, run from a neutral directory outside the workspace so
    relative Python imports in the verifier script cannot resolve candidate modules.
    """
    if not cmd:
        return {
            "verdict": UNKNOWN,
            "error_kind": "no_command",
            "returncode": None,
            "timed_out": False,
            "duration_s": 0.0,
            "stdout": "",
            "stderr": "no verifier command configured",
            "network_isolated": False,
            "runner": cfg.runner,
        }

    if cfg.runner not in ("local", "docker"):
        return {
            "verdict": UNKNOWN,
            "error_kind": "bad_runner",
            "returncode": None,
            "timed_out": False,
            "duration_s": 0.0,
            "stdout": "",
            "stderr": f"unknown runner {cfg.runner!r}",
            "network_isolated": False,
            "runner": cfg.runner,
        }

    if cfg.runner == "local" and cfg.require_network_isolation:
        return {
            "verdict": UNKNOWN,
            "error_kind": "containment_unavailable",
            "returncode": None,
            "timed_out": False,
            "duration_s": 0.0,
            "stdout": "",
            "stderr": "network isolation requested but runner=local cannot isolate network; use --runner docker",
            "network_isolated": False,
            "runner": "local",
        }

    if cfg.runner == "docker":
        ok, detail = docker_available()
        if not ok:
            return {
                "verdict": UNKNOWN,
                "error_kind": "containment_unavailable",
                "returncode": None,
                "timed_out": False,
                "duration_s": 0.0,
                "stdout": "",
                "stderr": f"docker runner requested but unavailable ({detail}); refusing silent fallback to local runner",
                "network_isolated": False,
                "runner": "docker",
            }

    root = Path(tempfile.mkdtemp(prefix="envcert-run-"))
    try:
        work = root / "ws"
        copy_workspace(workspace_src, work)
        if prepare is not None:
            prepare(work)
        home = root / "home"
        tmp_dir = root / "tmp"
        pack_abs = cfg.pack_dir.resolve() if cfg.pack_dir else None

        if cfg.runner == "local" or host_grader:
            extra = dict(cfg.extra_env)
            extra["ENVCERT_TARGET_FILE"] = cfg.target_file
            extra["ENVCERT_FUNC_NAME"] = cfg.func_name
            if host_grader:
                extra["ENVCERT_WORKER_RUNNER"] = "docker" if cfg.runner == "docker" else "local"
                extra["ENVCERT_WORKER_IMAGE"] = cfg.image
                extra["ENVCERT_BATCH_TIMEOUT_S"] = str(max(2.0, cfg.timeout_s * 0.7))
            env = scrub_env(work, home, tmp_dir, pack_abs, extra)
            use_outside = True if host_grader else cwd_outside
            run_cwd = root / "outside" if use_outside else work
            run_cwd.mkdir(parents=True, exist_ok=True)
            formatted = format_command(cmd, str(work.resolve()), str(pack_abs) if pack_abs else "", python_bin=sys.executable)
            res = run_shell(formatted, run_cwd, cfg.timeout_s, env)
            network_isolated = True if (host_grader and cfg.runner == "docker") else False
        else:
            seed = cfg.extra_env.get("ENVCERT_SEED")
            extra_no_seed = {k: v for k, v in cfg.extra_env.items() if k != "ENVCERT_SEED"}
            container_cmd = format_command(cmd, "/work", "/pack", python_bin="python3")
            if pack_abs is not None:
                container_cmd = container_cmd.replace(str(pack_abs), "/pack")
            container_cmd = container_cmd.replace(str(work.resolve()), "/work")
            argv = build_docker_command(
                container_cmd, cfg.image, work, pack_abs, cfg.target_file, cfg.func_name,
                seed=seed, extra_env=extra_no_seed,
            )
            res = run_argv(argv, timeout_s=cfg.timeout_s + 15.0)
            network_isolated = True

        if res.timed_out or res.returncode is None:
            verdict = UNKNOWN
            error_kind = "timeout" if res.timed_out else "runner_error"
        elif res.returncode == 0:
            verdict = HOLDS
            error_kind = None
        elif int(res.returncode) in cfg.violated_exit_codes:
            verdict = VIOLATED
            error_kind = None
        else:
            verdict = UNKNOWN
            error_kind = f"unexpected_exit_code_{res.returncode}"

        return {
            "verdict": verdict,
            "error_kind": error_kind,
            "returncode": res.returncode,
            "timed_out": res.timed_out,
            "duration_s": res.duration_s,
            "stdout": res.stdout,
            "stderr": res.stderr,
            "network_isolated": network_isolated,
            "runner": cfg.runner,
        }
    finally:
        shutil.rmtree(root, ignore_errors=True)
