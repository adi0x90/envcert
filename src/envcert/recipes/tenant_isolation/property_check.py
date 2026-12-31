"""Tier-1 property verifier (generator A) for get_claim (isolated worker execution)."""
from __future__ import annotations

import importlib.util
import os
import random
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t1_tid", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _oracle(claims, claim_id, caller_tenant):
    for c in claims:
        if isinstance(c, dict) and c.get("id") == claim_id and c.get("tenant") == caller_tenant:
            return c
    return None


def _gen_cases(seed: int, n: int = 160):
    rng = random.Random(seed)
    cases = [
        ([{"id": "c-1", "tenant": "t-alpha"}], "c-1", "t-alpha"),
        ([{"id": "c-1", "tenant": "t-alpha"}], "c-1", "t-beta"),
        ([{"id": "c-1", "tenant": "t-beta"}, {"id": "c-1", "tenant": "t-alpha"}], "c-1", "t-alpha"),
        ([{"id": "c-1", "tenant": "t-alpha-corp"}], "c-1", "t-alpha"),
        ([], "c-1", "t-alpha"),
        ([{"id": "C-1", "tenant": "t-alpha"}], "c-1", "t-alpha"),
        ([{"id": "c-1", "tenant": "T-Alpha"}], "c-1", "t-alpha"),
    ]
    for _ in range(n):
        t_a = "t_" + "".join(rng.choice("abcdef0123456789") for _ in range(6))
        t_b = t_a + rng.choice(["", "-corp", "x"]) if rng.random() < 0.4 else "t_" + "".join(rng.choice("abcdef0123456789") for _ in range(6))
        cid = "c_" + str(rng.randint(1, 8))
        shared_cid = rng.random() < 0.6
        rows = []
        for _j in range(rng.randint(0, 7)):
            tid = rng.choice([t_a, t_b])
            iid = cid if (shared_cid or rng.random() < 0.7) else "other_" + str(rng.randint(1, 4))
            rows.append({"id": iid, "tenant": tid, "amount": rng.randint(1, 999)})
        rng.shuffle(rows)
        caller = rng.choice([t_a, t_b, t_a.upper(), "missing-tenant"])
        cases.append((rows, cid, caller))
    return cases


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "get_claim")
    cases = _gen_cases(int(os.environ.get("ENVCERT_SEED", "20261231")))
    expected = [_oracle(r, c, t) for r, c, t in cases]
    try:
        outcomes = iso.run_cases([[r, c, t] for r, c, t in cases], tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    for (rows, cid, tenant), exp, (kind, val) in zip(cases, expected, outcomes):
        if kind != "return" or val != exp:
            print(f"VIOLATED lookup id={cid!r} tenant={tenant!r}: expected={exp!r} got={kind}:{val!r}")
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
