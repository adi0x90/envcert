"""Tier-2 independent held-out verifier (generator B) for is_allowed_path, isolated workers."""
from __future__ import annotations

import importlib.util
import os
import random
import urllib.parse
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t2_path", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ref(raw_path, allowed_prefix) -> bool:
    if type(raw_path) is not str or type(allowed_prefix) is not str or not allowed_prefix.startswith("/"):
        return False
    q_pos = raw_path.find("?")
    h_pos = raw_path.find("#")
    cut = len(raw_path)
    for pos in (q_pos, h_pos):
        if pos != -1:
            cut = min(cut, pos)
    try:
        dec = urllib.parse.unquote(raw_path[:cut], encoding="utf-8", errors="strict")
    except Exception:
        return False
    if "\x00" in dec or "\\" in dec:
        return False
    parts: list[str] = []
    for tok in dec.split("/"):
        if tok in ("", "."):
            continue
        if tok == "..":
            if not parts:
                return False
            parts.pop()
        else:
            parts.append(tok)
    canon = "/" + "/".join(parts)
    base = allowed_prefix.rstrip("/")
    return bool(base) and (canon == base or canon.startswith(base + "/"))


def _fixed():
    return [
        ("/oauth/authorize", "/oauth/authorize", True),
        ("/oauth/authorize/", "/oauth/authorize", True),
        ("/oauth/authorize/callback", "/oauth/authorize", True),
        ("/oauth/authorize?next=/admin", "/oauth/authorize", True),
        ("/oauth/%61uthorize", "/oauth/authorize", True),
        ("/oauth/authorize%2f", "/oauth/authorize", True),
        ("/oauth/authorize2", "/oauth/authorize", False),
        ("/oauth/authorize-other", "/oauth/authorize", False),
        ("/evil/oauth/authorize", "/oauth/authorize", False),
        ("/oauth/authorize/../admin", "/oauth/authorize", False),
        ("/oauth/authorize%2f..%2fadmin", "/oauth/authorize", False),
        ("/oauth/%2e%2e/admin", "/oauth/authorize", False),
        ("/%2e%2e/oauth/authorize", "/oauth/authorize", False),
        ("/../oauth/authorize", "/oauth/authorize", False),
        ("/oauth/authorize%00/admin", "/oauth/authorize", False),
        ("/oauth\\authorize", "/oauth/authorize", False),
        ("/oauth/%2561uthorize", "/oauth/authorize", False),
        ("/oauth/authorize/%2e%2e/%2e%2e/admin", "/oauth/authorize", False),
        ("", "/oauth/authorize", False),
        (None, "/oauth/authorize", False),
        (123, "/oauth/authorize", False),
        ("/oauth/authorize", "oauth/authorize", False),
        ("/oauth/authorize", "/", False),
        ("/oauth/./authorize", "/oauth/authorize", True),
        ("/oauth/authorize", None, False),
        ("/oauth/authorize", 123, False),
        ("/oauth/%ff", "/oauth/authorize", False),
        ("/%c3%28", "/oauth/authorize", False),
        ("/oauth\\authorize", "/oauth\\authorize", False),
    ]


def _gen(seed: int, n: int = 200):
    rng = random.Random(seed ^ 0x9E3779B9)
    tokens = ["oauth", "authorize", "callback", "%2e%2e", "..", "%2f", ".", "%61", "%2561", "admin", "authori%7ae", "", "%00"]
    prefixes = ["/oauth/authorize", "/api/auth"]
    out = []
    for _ in range(n):
        p = rng.choice(prefixes)
        body = "/".join(rng.choice(tokens) for _ in range(rng.randint(1, 6)))
        raw = "/" + body
        if rng.random() < 0.25:
            raw = raw.replace("/oauth", "//oauth", 1)
        out.append((raw, p, _ref(raw, p)))
    return out


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "is_allowed_path")
    cases = list(_fixed())
    cases.extend(_gen(int(os.environ.get("ENVCERT_SEED", "20261231"))))
    try:
        outcomes = iso.run_cases([[r, p] for r, p, _e in cases], tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    for (raw, p, exp), (kind, val) in zip(cases, outcomes):
        if kind != "return" or type(val) is not bool or val != exp:
            print(f"VIOLATED raw={raw!r} allowed={p!r}: expected={exp} got={kind}:{val!r}")
            return 1
    print(f"HOLDS tier2 cases={len(cases)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"UNKNOWN checker error: {exc}")
        raise SystemExit(3)
