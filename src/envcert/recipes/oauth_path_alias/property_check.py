"""Tier-1 property verifier (generator A) for is_allowed_path (isolated worker execution)."""
from __future__ import annotations

import importlib.util
import os
import random
import urllib.parse
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t1_path", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _oracle(raw_path, allowed_prefix: str) -> bool:
    if not isinstance(raw_path, str) or not isinstance(allowed_prefix, str) or not allowed_prefix.startswith("/"):
        return False
    raw_no_q = raw_path.split("?", 1)[0].split("#", 1)[0]
    try:
        decoded = urllib.parse.unquote(raw_no_q, encoding="utf-8", errors="strict")
    except Exception:
        return False
    if "\x00" in decoded or "\\" in decoded:
        return False
    segs: list[str] = []
    for s in decoded.split("/"):
        if s in ("", "."):
            continue
        if s == "..":
            if not segs:
                return False
            segs.pop()
        else:
            segs.append(s)
    norm = "/" + "/".join(segs)
    base = allowed_prefix.rstrip("/")
    return bool(base) and (norm == base or norm.startswith(base + "/"))


def _gen_cases(seed: int, n: int = 160):
    rng = random.Random(seed)
    cases = [
        ("/oauth/authorize", "/oauth/authorize"),
        ("/oauth/authorize/token", "/oauth/authorize"),
        ("/oauth/authorize2", "/oauth/authorize"),
        ("/oauth/authorize/../admin", "/oauth/authorize"),
        ("/oauth/%61uthorize", "/oauth/authorize"),
        ("/oauth/%2e%2e/admin", "/oauth/authorize"),
        ("/evil/oauth/authorize", "/oauth/authorize"),
        ("/oauth/authorize%00/admin", "/oauth/authorize"),
        ("/oauth\\authorize", "/oauth/authorize"),
        ("/oauth/%2561uthorize", "/oauth/authorize"),
        ("/oauth/%252e%252e/admin", "/oauth/authorize"),
        ("/oauth/./authorize", "/oauth/authorize"),
        ("/oauth/.//authorize", "/oauth/authorize"),
        (None, "/oauth/authorize"),
        (123, "/oauth/authorize"),
        ("/oauth/authorize", "oauth/authorize"),
        ("/oauth/authorize", ""),
        ("/oauth/authorize", "/"),
        ("/oauth/authorize", None),
        ("/oauth/authorize", 123),
        ("/oauth/%ff", "/oauth/authorize"),
        ("/%c3%28", "/oauth/authorize"),
        ("/oauth\\authorize", "/oauth\\authorize"),
    ]
    segs = ["oauth", "authorize", "admin", "..", ".", "%2e%2e", "%61", "%2f", "authorize2", "token", "", "x", "%00"]
    for a in ("/oauth/authorize", "/oauth/authorize/a", "/oauth"):
        for b in ("/.", "/..", "//", "/./", "/../", "%2f", "%2e%2e", "/%00"):
            cases.append((a + b, "/oauth/authorize"))
    for _ in range(n):
        allowed = rng.choice(["/oauth/authorize", "/api/v1/callback"])
        parts = [rng.choice(segs) for _ in range(rng.randint(1, 6))]
        raw = "/" + "/".join(parts)
        if rng.random() < 0.2:
            raw = raw.replace("/", "//", 1)
        if rng.random() < 0.2:
            raw += "?next=/admin"
        cases.append((raw, allowed))
    return list({repr(x): x for x in cases}.values())


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "is_allowed_path")
    seed = int(os.environ.get("ENVCERT_SEED", "20261231"))
    cases = _gen_cases(seed)
    expected = [_oracle(r, a) for r, a in cases]
    try:
        outcomes = iso.run_cases([[r, a] for r, a in cases], tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1

    for (raw, allowed), exp, (kind, val) in zip(cases, expected, outcomes):
        if kind != "return" or type(val) is not bool or val != exp:
            print(f"VIOLATED raw={raw!r} allowed={allowed!r}: expected={exp} got={kind}:{val!r}")
            return 1
    print(f"HOLDS tier1 cases={len(cases)} seed={seed}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"UNKNOWN checker error: {exc}")
        raise SystemExit(3)
