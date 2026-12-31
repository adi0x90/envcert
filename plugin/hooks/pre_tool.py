#!/usr/bin/env python3
"""Claude Code PreToolUse guard hook for envcert (stdlib only).

Protocol: reads Claude Code hook JSON on stdin, writes permission decision JSON on stdout,
exits 0 (structured permissionDecision protocol, never relies on exit-code 2 magic).

Configuration via environment:
  ENVCERT_PROTECT       colon-separated paths or globs protected against agent edits
                        (e.g. "pack/**:stamp.json:audit.json"). Also blocks Bash commands
                        containing write verbs together with protected path stems.
  ENVCERT_PROTECT_READ  colon-separated paths or globs additionally blocked from Read tools
                        (e.g. "pack/heldout.py:pack/positives/**:pack/negatives/**").
                        Patterns must not contain ':' (macOS/Linux paths).

Fail-closed behavior: if ENVCERT_PROTECT or ENVCERT_PROTECT_READ is non-empty and stdin is not
valid JSON, denies the tool call. The authoritative guarantee in CI is `envcert verify`
(frozen tests restored from base + pack hashes), not shell string matching.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path


def _glob_regex(pat: str) -> re.Pattern[str]:
    esc = re.escape(pat.replace("\\", "/"))
    # re.escape escapes * as \* and ** as \*\* (Python 3.7+)
    esc = esc.replace(r"\*\*", "\x00").replace(r"\*", "[^/]*").replace("\x00", ".*")
    return re.compile(r"^" + esc + r"$")


def _matches(rel_posix: str, patterns: list[str]) -> bool:
    rel_clean = rel_posix.replace("\\", "/").lstrip("/")
    for raw in patterns:
        s = raw.strip().replace("\\", "/")
        is_abs = s.startswith("/")
        pat = s.rstrip("/").lstrip("/") if is_abs else s.strip("/")
        if not pat:
            continue
        target = rel_clean
        has_magic = any(ch in pat for ch in "*?[")
        if has_magic:
            if _glob_regex(pat).match(target):
                return True
        else:
            if target == pat or target.startswith(pat + "/"):
                return True
    return False


def _candidate_rels(cwd: Path, target: str) -> list[str]:
    try:
        base_real = cwd.resolve()
    except OSError:
        base_real = cwd
    abs_p = Path(target)
    if not abs_p.is_absolute():
        abs_p = base_real / target
    abs_lex = Path(os.path.abspath(str(abs_p)))

    # Resolve nearest existing ancestor for not-yet-created files
    cur = abs_p
    missing: list[str] = []
    real = abs_p
    for _ in range(200):
        try:
            r = cur.resolve(strict=True)
            real = Path(r, *reversed(missing)) if missing else Path(r)
            break
        except OSError:
            if cur.parent == cur:
                break
            missing.append(cur.name)
            cur = cur.parent

    rels: set[str] = set()
    for cand in (abs_lex, real):
        try:
            rel = cand.relative_to(base_real).as_posix()
            if not (rel == ".." or rel.startswith("../")):
                rels.add(rel)
        except ValueError:
            pass
        rels.add(cand.as_posix().lstrip("/"))
    return sorted(rels)


def _deny(reason: str) -> None:
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": reason,
        }
    }))


def main() -> int:
    protect_w = [p for p in os.environ.get("ENVCERT_PROTECT", "").split(":") if p.strip()]
    protect_r = [p for p in os.environ.get("ENVCERT_PROTECT_READ", "").split(":") if p.strip()]

    raw = sys.stdin.read()
    if not raw.strip():
        if protect_w or protect_r:
            _deny("envcert guard received empty stdin with protected paths configured (fail closed).")
        return 0
    try:
        payload = json.loads(raw)
        if not isinstance(payload, dict):
            raise ValueError("payload not object")
    except Exception:
        if protect_w or protect_r:
            _deny("envcert guard received malformed JSON payload with protected paths configured (fail closed).")
        return 0

    tool = str(payload.get("tool_name") or payload.get("toolName") or "")
    inp = payload.get("tool_input") or payload.get("input") or {}
    if not isinstance(inp, dict):
        inp = {}
    cwd = Path(str(payload.get("cwd") or os.getcwd()))

    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit", "edit", "write"):
        targets = [inp.get(k) for k in ("file_path", "path", "notebook_path")]
        for t in targets:
            if isinstance(t, str) and t:
                rels = _candidate_rels(cwd, t)
                if _matches_any(rels, protect_w):
                    _deny(f"envcert policy blocks agent modification of protected verification file: {t}. Edit source code, not tests, held-out packs, or stamps.")
                    return 0
    elif tool in ("Read", "read"):
        for k in ("file_path", "path"):
            t = inp.get(k)
            if isinstance(t, str) and t and protect_r:
                rels = _candidate_rels(cwd, t)
                if _matches_any(rels, protect_r):
                    _deny(f"envcert policy keeps held-out verifier files unreadable in this session: {t}.")
                    return 0
    elif tool in ("Bash", "bash"):
        cmd = str(inp.get("command") or "")
        if protect_w:
            write_verb = re.search(r"\b(rm|mv|cp|tee|sed\s+-i|chmod|chown|git\s+(checkout|restore|apply))\b|>{1,2}", cmd)
            if write_verb:
                for pat in protect_w:
                    stem = pat.replace("**", "").replace("*", "").strip("/")
                    if len(stem) >= 3 and stem in cmd:
                        _deny(f"envcert policy blocks shell modification of protected path stem '{stem}'.")
                        return 0
    return 0


def _matches_any(rels: list[str], patterns: list[str]) -> bool:
    return any(_matches(r, patterns) for r in rels)


if __name__ == "__main__":
    raise SystemExit(main())
