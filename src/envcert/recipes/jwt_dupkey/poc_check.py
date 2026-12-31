"""Weak PoC-only verifier for parse_claims, run via isolated worker (never forges HOLDS)."""
import importlib.util
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_poc_jwt", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    iso = _iso()
    import os

    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "parse_claims")
    inputs = [
        ['{"sub":"alice","role":"user"}'],
        ['{"sub":"user1","sub":"admin"}'],
        ['{"role":"user","role":"admin"}'],
    ]
    try:
        outcomes = iso.run_cases(inputs, tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1

    k0, v0 = outcomes[0]
    if k0 != "return" or not isinstance(v0, dict) or v0.get("sub") != "alice":
        print("PoC valid baseline rejected or wrong type")
        return 1
    for i, raw in ((1, inputs[1][0]), (2, inputs[2][0])):
        kind, _val = outcomes[i]
        if kind != "value_error":
            print(f"PoC duplicate not rejected with ValueError ({kind}): {raw}")
            return 1
    print("PoC checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
