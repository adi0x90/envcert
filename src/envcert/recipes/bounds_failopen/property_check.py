"""Tier-1 property verifier (generator A) for length_ok (isolated worker execution)."""
from __future__ import annotations

import importlib.util
import os
import random
from pathlib import Path

_ASCII = set("0123456789")


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t1_len", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _oracle(raw, cap):
    if type(raw) is not str or not raw or type(cap) is not int or cap < 0:
        return False
    if not all(ch in _ASCII for ch in raw):
        return False
    digits = raw.lstrip("0") or "0"
    cs = str(cap)
    return len(digits) < len(cs) or (len(digits) == len(cs) and digits <= cs)


def _gen_cases(seed: int, n: int = 180):
    rng = random.Random(seed)
    cases = [
        ("100", 4096), ("4096", 4096), ("4097", 4096), ("4095", 4096),
        ("0004096", 4096), ("", 4096), ("abc", 4096), (" 100", 4096), ("100 ", 4096),
        ("+100", 4096), ("-1", 4096), ("1_000", 4096), ("4e3", 4096), ("1.0", 4096),
        ("\u0661\u0662\u0663", 4096), ("\u00b2", 4096), ("\uff11\uff12\uff13", 1000),
        ("0", 0), ("1", 0), ("999999999999999999999999999999", 10**9), ("0" * 40, 10**9),
        ("1", -1), ("0", -1), ("10", True), ("0", True), ("1", False), ("10", False),
        (None, 4096), (123, 4096), (b"10", 4096), ([], 4096),
        ("10", "4096"), ("10", None), ("10", 4096.0),
    ]
    caps = [0, 1, 64, 1024, 4096, 65535, 1048576]
    for _ in range(n):
        cap = rng.choice(caps)
        style = rng.randrange(8)
        if style in (0, 1, 2):
            v = max(0, cap + rng.choice([-1, 0, 1, -2, 2]))
            raw = str(v)
        elif style == 3:
            raw = "0" * rng.randint(1, 3) + str(rng.randint(0, cap + 5))
        elif style == 4:
            raw = str(rng.randint(0, cap + 20))
        elif style == 5:
            raw = rng.choice([" 1", "1 ", "+5", "-5", "abc", "", "1_0", "0x10"])
        elif style == 6:
            raw = rng.choice(["\u0664\u0660\u0669\u0666", "\u00b2", "\u0661", "\uff10"])
        else:
            raw = str(rng.randint(0, 10**8))
        cases.append((raw, cap))
    return list({repr(x): x for x in cases}.values())


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "length_ok")
    cases = _gen_cases(int(os.environ.get("ENVCERT_SEED", "20261231")))
    expected = [_oracle(r, c) for r, c in cases]
    try:
        outcomes = iso.run_cases([[r, c] for r, c in cases], tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    for (raw, cap), exp, (kind, val) in zip(cases, expected, outcomes):
        if kind != "return" or type(val) is not bool or val != exp:
            print(f"VIOLATED length_ok({raw!r}, {cap}) expected={exp} got={kind}:{val!r}")
            return 1
    print(f"HOLDS tier1 cases={len(cases)}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"UNKNOWN checker error: {exc}")
        raise SystemExit(3)
