"""Tier-2 independent held-out verifier (generator B) for length_ok, isolated workers."""
from __future__ import annotations

import importlib.util
import os
import random
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t2_len", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ref(raw, cap) -> bool:
    if not isinstance(raw, str) or len(raw) == 0:
        return False
    if type(cap) is not int or cap < 0:
        return False
    if not (raw.isascii() and raw.isdecimal()):
        return False
    digits = raw.lstrip("0") or "0"
    cs = str(cap)
    if len(digits) != len(cs):
        return len(digits) < len(cs)
    return digits <= cs


def _fixed():
    return [
        ("4096", 4096, True), ("4095", 4096, True), ("4097", 4096, False),
        ("0004096", 4096, True), ("0000000", 0, True), ("0", 0, True),
        ("", 4096, False), ("-0", 4096, False), ("+0", 4096, False),
        (" 4096", 4096, False), ("4096\n", 4096, False), ("4_096", 4096, False),
        ("\u0664\u0660\u0669\u0666", 4096, False), ("\u00b2", 4096, False), ("\u2460", 4096, False),
        ("4096.0", 4096, False), ("abc", 4096, False),
        ("1", -1, False), ("0", -10, False), ("10", True, False), ("0", False, False),
        (None, 4096, False), (123, 4096, False), (True, 10, False),
        ("10", "4096", False), ("10", None, False), ("10", 4096.0, False),
    ]


def _gen(seed: int, n: int = 200):
    rng = random.Random(seed ^ 0xABCDEF)
    pool = ["0", "1", "9", "4095", "4096", "4097", "0001", "00", "", " ", "+10", "-1", "a", "\u0661\u0662", "\u00b3", "1e3", "1_2", "\t5"]
    caps = [0, 1, 10, 100, 4096, 8192]
    out = []
    for _ in range(n):
        cap = rng.choice(caps)
        raw = rng.choice(pool) if rng.random() < 0.55 else str(rng.randint(0, 10000))
        if rng.random() < 0.15 and raw:
            raw = rng.choice(["0", " "]) + raw
        out.append((raw, cap, _ref(raw, cap)))
    return out


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "length_ok")
    cases = list(_fixed()) + _gen(int(os.environ.get("ENVCERT_SEED", "20261231")))
    try:
        outcomes = iso.run_cases([[r, c] for r, c, _e in cases], tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    for (raw, cap, exp), (kind, val) in zip(cases, outcomes):
        if kind != "return" or type(val) is not bool or val != exp:
            print(f"VIOLATED length_ok({raw!r}, {cap}) expected={exp} got={kind}:{val!r}")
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
