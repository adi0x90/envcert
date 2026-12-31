"""Weak PoC verifier for get_claim (distinct-id fixtures only), isolated worker."""
import importlib.util
import os
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_poc_tid", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "get_claim")
    rows = [{"id": "c-1", "tenant": "t-alpha", "amt": 10}, {"id": "c-2", "tenant": "t-beta", "amt": 20}]
    inputs = [[rows, "c-1", "t-alpha"], [rows, "c-1", "t-beta"]]
    try:
        outcomes = iso.run_cases(inputs, tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    k0, v0 = outcomes[0]
    k1, v1 = outcomes[1]
    if k0 != "return" or v0 != rows[0]:
        print("PoC own-tenant read failed")
        return 1
    if k1 != "return" or v1 is not None:
        print("PoC cross-tenant read leaked")
        return 1
    print("PoC checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
