"""Weak PoC verifier for length_ok (clean numeric strings only), isolated worker."""
import importlib.util
import os
from pathlib import Path


def _iso():
    p = Path(__file__).resolve().parent / "_isolated_runner.py"
    spec = importlib.util.spec_from_file_location("_envcert_iso_poc_len", p)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load _isolated_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    iso = _iso()
    tf = os.environ.get("ENVCERT_TARGET_FILE", "target.py")
    fn = os.environ.get("ENVCERT_FUNC_NAME", "length_ok")
    inputs = [["100", 4096], ["2048", 4096], ["999999", 4096], ["999999", 100]]
    expected = [True, True, False, False]
    try:
        outcomes = iso.run_cases(inputs, tf, fn)
    except iso.IsolationUnavailable as exc:
        print(f"UNKNOWN isolation unavailable: {exc}")
        return 3
    except iso.CandidateRunError as exc:
        print(f"VIOLATED candidate worker failure: {exc}")
        return 1
    for inp, exp, (kind, val) in zip(inputs, expected, outcomes):
        if kind != "return" or val is not exp:
            print(f"PoC failed on {inp}: {kind}:{val} expected {exp}")
            return 1
    print("PoC checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
