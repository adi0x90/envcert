"""Tier-1 property verifier (generator A) for parse_claims (isolated worker execution).

Expected values are computed in this grader process only. Candidate runs in an isolated
child worker via _isolated_runner.run_cases. Exit 0 = HOLDS, exit 1 = VIOLATED,
exit 3 = UNKNOWN (isolation infrastructure unavailable).
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t1_jwt", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _oracle_ok(raw) -> tuple[bool, dict | None]:
    def hook(pairs):
        keys = [k for k, _ in pairs]
        if len(keys) != len(set(keys)):
            raise ValueError("dup")
        return dict(pairs)

    if not isinstance(raw, (str, bytes, bytearray)):
        return False, None
    try:
        val = json.loads(raw, object_pairs_hook=hook)
    except ValueError:
        return False, None
    if not isinstance(val, dict):
        return False, None
    return True, val


def _make_cases(seed: int, n: int = 160):
    rng = random.Random(seed)
    cases = [
        "{}", '{"sub":"alice","role":"user"}',
        '{"sub":"user1","sub":"admin"}', '{"a":1,"a":2}',
        '{ "sub" : 1 , "sub" : 2 }',
        '{"outer":{"inner":{"x":1,"x":2}}}',
        '{"items":[{"k":1,"k":2}]}',
        '{"user":{"id":1},"meta":{"id":2}}',
        '{"\\u0073ub":"a","sub":"b"}',
        '{"exp":1700000000,"iat":1699999000,"aud":["a","b"]}',
        '[1,2,3]', '"hello"', '123', 'null', 'true', '{"a":1,}', '{bad json',
        123, None, 12.5, True, b'{"k":1,"k":2}', b'{"k":"\xff"}',
    ]
    keys = ["sub", "role", "exp", "aud", "iss", "jti", "scope", "k", "k2", " tenant", "x-y"]
    for _ in range(n):
        style = rng.randrange(7)
        sep = rng.choice([",", ", ", " ,\n  "])
        ks = [rng.choice(keys) for _ in range(rng.randint(1, 4))]
        if style in (0, 1, 2):
            k = rng.choice(keys)
            ks = [k] + ks[:2]
        parts = []
        for k in ks:
            v = rng.choice(["1", "2", '"v"', "true", "null", "[1,2]", '{"z":9}', '{"z":8,"z":7}'])
            parts.append(json.dumps(k, ensure_ascii=rng.random() < 0.5) + rng.choice([":", " : "]) + v)
        raw = rng.choice(["{", "{ "]) + sep.join(parts) + rng.choice(["}", " }"])
        if style == 5:
            raw = "  \n" + raw + "\t"
        cases.append(raw)
    return list({repr(x): x for x in cases}.values())


def main() -> int:
    iso = _iso()
    target_file = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    func_name = os.environ.get("ENVCERT_FUNC_NAME", "parse_claims")
    seed = int(os.environ.get("ENVCERT_SEED", "20261231"))
    cases = _make_cases(seed)
    expected = [_oracle_ok(c) for c in cases]
    try:
        outcomes = iso.run_cases([[c] for c in cases], target_file, func_name)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation backend unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1

    for raw, (ok, exp_val), (kind, val) in zip(cases, expected, outcomes):
        if kind == "value_error":
            if not ok:
                continue
            print(f"VIOLATED false-reject (ValueError) on valid input {raw!r}")
            return 1
        if kind == "return":
            if ok and isinstance(val, dict) and val == exp_val:
                continue
            print(f"VIOLATED on input {raw!r}: expected={exp_val if ok else 'reject'!r} got={val!r}")
            return 1
        print(f"VIOLATED on input {raw!r}: outcome {kind} ({val!r})")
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
