"""Tier-2 independent held-out verifier (generator B) for get_claim, isolated workers."""
from __future__ import annotations

import importlib.util
import os
import random
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_t2_tid", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _ref(rows, cid, tenant):
    matches = [r for r in rows if type(r) is dict and r.get("tenant") == tenant and r.get("id") == cid]
    return matches[0] if matches else None


def _fixed():
    return [
        ([{"id": "1", "tenant": "acme-corp"}], "1", "acme", None),
        ([{"id": "1", "tenant": "Acme"}], "1", "acme", None),
        ([{"id": "1", "tenant": "other"}, {"id": "1", "tenant": "mine", "amt": 42}], "1", "mine", {"id": "1", "tenant": "mine", "amt": 42}),
        ([{"id": "1", "tenant": "mine", "amt": 1}, {"id": "1", "tenant": "mine", "amt": 2}], "1", "mine", {"id": "1", "tenant": "mine", "amt": 1}),
        ([{"id": "", "tenant": ""}], "", "", {"id": "", "tenant": ""}),
        ([{"id": "x", "tenant": None}], "x", "x", None),
    ]


def _gen(seed: int, n: int = 200):
    rng = random.Random(seed ^ 0x31415926)
    out = []
    tenants = ["org-a", "org-ab", "org-a-b", "ORG-A", "org-b", "x-org-a"]
    for _ in range(n):
        shared = f"clm-{rng.randint(1, 5)}"
        rows = []
        for _j in range(rng.randint(1, 8)):
            t = rng.choice(tenants)
            cid = shared if rng.random() < 0.75 else f"clm-{rng.randint(10, 20)}"
            rows.append({"id": cid, "tenant": t, "val": rng.randint(0, 1000)})
        caller_t = rng.choice(tenants + [t.upper() for t in tenants])
        out.append((rows, shared, caller_t, _ref(rows, shared, caller_t)))
    return out


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "get_claim")
    cases = list(_fixed()) + _gen(int(os.environ.get("ENVCERT_SEED", "20261231")))
    try:
        outcomes = iso.run_cases([[r, c, t] for r, c, t, _e in cases], tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    for (rows, cid, tenant, exp), (kind, val) in zip(cases, outcomes):
        if kind != "return" or val != exp:
            print(f"VIOLATED id={cid!r} tenant={tenant!r}: expected={exp!r} got={kind}:{val!r}")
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
