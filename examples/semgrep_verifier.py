#!/usr/bin/env python3
"""Semgrep rule verifier wrapper for `envcert audit`.

Usage as an envcert verifier command (exit 0 means candidate source passes rules):
  python3 /path/to/semgrep_verifier.py --config rules/security.yml

Contract enforced by wrapper (requires `semgrep` binary on PATH inside the runner):
  - Candidate violates rules (results non-empty): exit 1 -> VIOLATED (kill) under default violated_exit_codes=[1]
  - Semgrep errors with zero findings (parse error, invalid rule, partial scan failure): exit 2 -> UNKNOWN
    (never counted as a pass or a kill: a rule file that fails to parse cannot certify or kill candidates)
  - Zero findings and zero errors: exit 0 -> HOLDS
  - semgrep binary missing: exit 127 -> UNKNOWN (never counted as a kill)

Only runs Semgrep when invoked; `envcert` itself never shells out to semgrep directly.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def evaluate_semgrep_report(report: dict) -> tuple[int, str]:
    results = report.get("results") or []
    errors = report.get("errors") or []
    if results:
        paths = sorted({str(r.get("path", "?")) for r in results if isinstance(r, dict)})
        return 1, f"{len(results)} Semgrep finding(s) in {', '.join(paths[:5])}"
    if errors:
        return 2, f"Semgrep reported {len(errors)} error(s) with no findings (partial/failed analysis; UNKNOWN)"
    return 0, "no Semgrep findings and no scan errors"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Run Semgrep as an envcert verifier command")
    ap.add_argument("--config", required=True, help="Semgrep rules file or directory")
    ap.add_argument("--timeout-s", type=float, default=60.0)
    args = ap.parse_args(argv)

    binary = shutil.which("semgrep")
    if not binary:
        print("semgrep binary not found on PATH", file=sys.stderr)
        return 127

    workspace = Path(os.environ.get("ENVCERT_WORKSPACE", ".")).resolve()
    try:
        proc = subprocess.run(
            [binary, "scan", "--config", str(Path(args.config).resolve()), "--json", "--quiet", "--metrics", "off", str(workspace)],
            capture_output=True, text=True, timeout=args.timeout_s, check=False,
        )
    except subprocess.TimeoutExpired:
        print("semgrep timed out (UNKNOWN)", file=sys.stderr)
        return 2

    try:
        report = json.loads(proc.stdout or "{}")
        if not isinstance(report, dict):
            raise ValueError("semgrep JSON root is not an object")
    except Exception as exc:
        print(f"semgrep output unparseable ({exc}); stderr={proc.stderr[-400:]}", file=sys.stderr)
        return 2

    code, message = evaluate_semgrep_report(report)
    print(message)
    if code != 0:
        print(f"[semgrep wrapper] {message} (exit {code})", file=sys.stderr)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
