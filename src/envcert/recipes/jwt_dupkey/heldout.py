"""Tier-2 held-out verifier (independent generator B) for parse_claims, isolated workers.

Grader owns expected values and runs in parent process. Candidate runs in isolated child worker.
Exit 0 = HOLDS, exit 1 = VIOLATED (including candidate timeout / worker exit / protocol breach),
exit 3 = UNKNOWN (isolation backend unavailable or checker error).
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t2_jwt", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _expected_outcome(text: str):
    def hook(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate")
            out[k] = v
        return out

    try:
        val = json.loads(text, object_pairs_hook=hook)
    except ValueError:
        return None
    return val if type(val) is dict else None


def _fixed_boundary_cases():
    return [
        ('{"sub":"user1","sub":"admin"}', None),
        ('{"role":"user","role":"admin"}', None),
        ('{"\\u0073ub":1,"sub":2}', None),
        ('{"sub":1,"\\u0073ub":2}', None),
        ('{"a":{"b":1,"b":2}}', None),
        ('{"arr":[{"q":1,"q":2}]}', None),
        ('{"arr":[[{"q":1,"q":2}]]}', None),
        ('{"user":{"id":1},"meta":{"id":2}}', {"user": {"id": 1}, "meta": {"id": 2}}),
        ('{}', {}),
        ('{"exp":1700000000,"iat":1699999000,"aud":["a","b"],"sub":"s1"}', {"exp": 1700000000, "iat": 1699999000, "aud": ["a", "b"], "sub": "s1"}),
        ('{"caf\u00e9":1,"cafe\u0301":2}', {"caf\u00e9": 1, "cafe\u0301": 2}),
        (b'{"k":1,"k":2}', None),
        (b'{"k":"v","n":2}', {"k": "v", "n": 2}),
        (b'{"k":"\xff"}', None),
        ('[]', None), ('null', None), ('42', None), ('"str"', None), ('true', None),
        ('{"a":1,"a":2,"a":3}', None),
        ('{"x":1,"y":{"x":1},"z":[{"x":2}]}', {"x": 1, "y": {"x": 1}, "z": [{"x": 2}]}),
        (123, None), (None, None), (True, None), (["a"], None),
    ]


def _random_cases(seed: int, n: int = 200) -> list[str]:
    rng = random.Random(seed ^ 0x5DEECE66D)
    pool = ["sub", "role", "exp", "aud", "azp", "nonce", "email", "grp", "a", "b", "k\u00e9y"]
    out: list[str] = []
    for _ in range(n):
        depth = rng.choice([0, 0, 1, 2])
        base_keys = [rng.choice(pool) for _ in range(rng.randint(1, 4))]
        if rng.random() < 0.55:
            chosen = rng.choice(pool)
            pos = rng.randint(0, len(base_keys))
            base_keys.insert(pos, chosen)
        members = []
        for k in base_keys:
            k_enc = json.dumps(k, ensure_ascii=True) if rng.random() < 0.25 else json.dumps(k, ensure_ascii=False)
            if depth == 0:
                v = rng.choice(["0", "1", '"s"', "false", "[]", "[1,2]"])
            else:
                inner = rng.choice(['{"i":1}', '{"i":1,"i":2}', '{"j":2}'])
                v = inner if depth == 2 else rng.choice(["1", '"x"', inner])
            members.append(k_enc + rng.choice([":", " :  "]) + v)
        sep = rng.choice([",", ", ", ",\n"])
        raw = "{" + sep.join(members) + "}"
        if rng.random() < 0.2:
            raw = "\n  " + raw + "  "
        out.append(raw)
    return out


def main() -> int:
    iso = _iso()
    target_file = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    func_name = os.environ.get("ENVCERT_FUNC_NAME", "parse_claims")
    cases = list(_fixed_boundary_cases())
    seed = int(os.environ.get("ENVCERT_SEED", "20261231"))
    for raw in _random_cases(seed):
        cases.append((raw, _expected_outcome(raw)))
    try:
        outcomes = iso.run_cases([[c] for c, _exp in cases], target_file, func_name)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation backend unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1

    for (raw, expected), (kind, val) in zip(cases, outcomes):
        if kind == "value_error":
            if expected is None:
                continue
            print(f"VIOLATED rejected valid input {raw!r} (expected {expected!r})")
            return 1
        if kind == "return":
            if expected is not None and isinstance(val, dict) and val == expected:
                continue
            print(f"VIOLATED on input {raw!r}: expected={expected!r} got={val!r}")
            return 1
        print(f"VIOLATED on input {raw!r}: outcome {kind} ({val!r})")
        return 1
    print(f"HOLDS tier2 cases={len(cases)} seed={seed}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception as exc:
        print(f"UNKNOWN checker error: {exc}")
        raise SystemExit(3)
