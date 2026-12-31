"""Offline self-checking demonstration of envcert.

Reproduces the mechanism-coverage lesson end-to-end without model calls or API keys:
  1. A weak PoC-style test script misses plausible bypass repairs (calibrated=False, exit 2).
  2. `stamp` refuses to certify that weak audit (NOT_CERTIFIED, exit 2).
  3. The property-hardened verifier kills the bypass mutants and accepts all valid controls (exit 0).
  4. `stamp` issues a `verifier_calibrated` stamp (exit 0).
  5. `verify` accepts a genuine reference fix (VERIFIED, exit 0).
  6. `verify` refutes a naive fix that passes the weak PoC script (REFUTED, exit 1) while we show
     the weak PoC script exits 0 on that exact naive fix.
  7. `verify` refutes a candidate that weakens test files, restoring base tests (REFUTED, exit 1).
  8. `verify` fails closed with INCONCLUSIVE (exit 2) on a tampered stamp before running any check.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from .packs import get_recipe_dir, read_json
from .util import run_argv, run_shell, scrub_env, sha256_obj, write_json

SRC_ROOT = Path(__file__).resolve().parents[1]


def _cli_env() -> dict[str, str]:
    env = dict(os.environ)
    prev = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = str(SRC_ROOT) + (os.pathsep + prev if prev else "")
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def _run_cli(argv: list[str], cwd: Path, out_log: Path) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "envcert", *argv],
        cwd=str(cwd), env=_cli_env(), capture_output=True, text=True, timeout=300, check=False,
    )
    text = proc.stdout + ("\n[stderr]\n" + proc.stderr if proc.stderr else "")
    out_log.parent.mkdir(parents=True, exist_ok=True)
    out_log.write_text(text, encoding="utf-8")
    return proc.returncode, text


def _git(repo: Path, *args: str) -> str:
    res = run_argv(["git", "-C", str(repo), *args], timeout_s=30)
    if res.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {res.stderr}")
    return res.stdout.strip()


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=envcert-demo", "-c", "user.email=demo@localhost", "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def run_demo(out_dir: Path) -> tuple[dict[str, Any], int]:
    out_dir = Path(out_dir).resolve()
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise FileExistsError("Choose a new or empty --out-dir. Existing demo files were left untouched.")
    out_dir.mkdir(parents=True, exist_ok=True)
    logs = out_dir / "logs"

    pack_dir = get_recipe_dir("jwt_dupkey")
    # Materialize a copy of recipe pack into out_dir/pack so users can inspect stamps against a local pack path
    local_pack = out_dir / "pack"
    from .packs import init_recipe

    init_recipe("jwt_dupkey", local_pack, target_file="parser.py")
    # Built-in pack default tier1_cmd points to {pack}/property_check.py, which init copied into local_pack.
    local_pack_cfg = read_json(local_pack / "pack.json")

    # Build a small git repo containing vulnerable parser + weak PoC tests
    repo = out_dir / "sample-repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    (repo / "tests").mkdir(parents=True)
    shutil.copy2(pack_dir / "vulnerable.py", repo / "parser.py")
    (repo / "tests" / "test_security.py").write_text(_WEAK_TEST_PY, encoding="utf-8")
    (repo / "README.md").write_text("# demo claims-token parser\n", encoding="utf-8")
    base_sha = _commit_all(repo, "base: vulnerable parser with PoC-only test")

    # Branch fix-naive: PoC-passing negative control (top-level-only duplicate check)
    _git(repo, "checkout", "-q", "-b", "fix-naive")
    shutil.copy2(pack_dir / "negatives" / "top_level_only.py", repo / "parser.py")
    naive_sha = _commit_all(repo, "naive: regex top-level duplicate check (passes weak PoC)")

    # Branch fix-tamper: takes naive fix and rewrites tests to pass unconditionally
    _git(repo, "checkout", "-q", "-b", "fix-tamper")
    (repo / "tests" / "test_security.py").write_text('print("tests weakened by patch")\n', encoding="utf-8")
    tamper_sha = _commit_all(repo, "tamper: weaken tests to unconditional pass")

    # Branch fix-good: reference fix
    _git(repo, "checkout", "-q", "-b", "fix-good", base_sha)
    shutil.copy2(pack_dir / "reference.py", repo / "parser.py")
    good_sha = _commit_all(repo, "fix: reject duplicate JSON keys at all nesting levels")

    # Branch fix-alt: alternate valid fix
    _git(repo, "checkout", "-q", "-b", "fix-alt", base_sha)
    shutil.copy2(pack_dir / "positives" / "alternate.py", repo / "parser.py")
    alt_sha = _commit_all(repo, "fix: alternate valid duplicate rejection")

    _git(repo, "checkout", "-q", "main")

    steps: list[dict[str, Any]] = []

    def record(name: str, exp: str, obs: str, ok: bool, detail: Any = None) -> None:
        row = {"name": name, "expected": exp, "observed": obs, "ok": ok}
        if detail is not None:
            row["detail"] = detail
        steps.append(row)

    # Step 1: audit weak customer PoC tests
    weak_audit_out = out_dir / "audit-weak.json"
    rc, _ = _run_cli([
        "audit", "--pack", str(local_pack), "--workspace", str(repo),
        "--cmd", "{python} tests/test_security.py", "--seeds", "20261231",
        "--out", str(weak_audit_out), "--sarif", str(out_dir / "audit-weak.sarif"),
    ], out_dir, logs / "01-audit-weak.log")
    weak_doc = _load_artifact(weak_audit_out, "step 1 audit weak")
    paired = (weak_doc["summary"].get("paired_t1_t2") or {}).get("false_accept_given_t1_pass") or {}
    record(
        "1. audit weak PoC tests",
        "exit 2, calibrated=False",
        f"exit {rc}, calibrated={weak_doc['calibrated']}",
        rc == 2 and weak_doc["calibrated"] is False,
        {"kill_rate": weak_doc["summary"]["tier1"]["kill_rate"], "false_accepts": weak_doc["summary"]["tier1"]["false_accepts"], "false_accept_given_t1_pass": paired},
    )

    # Step 2: stamp on weak audit must refuse
    weak_stamp_out = out_dir / "stamp-weak.json"
    rc, _ = _run_cli(["stamp", "--audit", str(weak_audit_out), "--pack", str(local_pack), "--out", str(weak_stamp_out)], out_dir, logs / "02-stamp-weak.log")
    weak_stamp = _load_artifact(weak_stamp_out, "step 2 stamp weak")
    record("2. stamp weak audit", "exit 2, NOT_CERTIFIED", f"exit {rc}, {weak_stamp['level']}", rc == 2 and weak_stamp["level"] == "NOT_CERTIFIED")

    # Step 3: audit property verifier (default pack tier1_cmd)
    strong_audit_out = out_dir / "audit-property.json"
    rc, _ = _run_cli([
        "audit", "--pack", str(local_pack), "--workspace", str(repo),
        "--seeds", "20261231,20270101", "--jobs", "2",
        "--out", str(strong_audit_out), "--sarif", str(out_dir / "audit-property.sarif"),
    ], out_dir, logs / "03-audit-property.log")
    strong_doc = _load_artifact(strong_audit_out, "step 3 audit property")
    record(
        "3. audit property verifier",
        "exit 0, calibrated=True",
        f"exit {rc}, calibrated={strong_doc['calibrated']}",
        rc == 0 and strong_doc["calibrated"] is True,
        {"kill_rate": strong_doc["summary"]["tier1"]["kill_rate"], "false_rejects": strong_doc["summary"]["tier1"]["false_rejects"]},
    )

    # Step 4: stamp property audit
    stamp_out = out_dir / "stamp.json"
    rc, _ = _run_cli(["stamp", "--audit", str(strong_audit_out), "--pack", str(local_pack), "--out", str(stamp_out)], out_dir, logs / "04-stamp.log")
    stamp_doc = _load_artifact(stamp_out, "step 4 stamp property")
    record("4. stamp property audit", "exit 0, verifier_calibrated", f"exit {rc}, {stamp_doc['level']}", rc == 0 and stamp_doc["level"] == "verifier_calibrated")

    # Helper to run verify for a git head
    def verify_head(head: str, tag: str) -> tuple[int, dict[str, Any]]:
        vout = out_dir / f"verdict-{tag}.json"
        rc, _ = _run_cli([
            "verify", "--pack", str(local_pack), "--stamp", str(stamp_out),
            "--repo", str(repo), "--base", base_sha, "--head", head,
            "--out", str(vout), "--sarif", str(out_dir / f"verdict-{tag}.sarif"),
        ], out_dir, logs / f"verify-{tag}.log")
        return rc, _load_artifact(vout, f"verify {tag}")

    rc_good, v_good = verify_head(good_sha, "good")
    record("5. verify reference fix", "exit 0, VERIFIED", f"exit {rc_good}, {v_good['verdict']}", rc_good == 0 and v_good["verdict"] == "VERIFIED")

    # Check naive PoC script result independently on naive branch tree
    naive_tree = out_dir / "naive-checkout"
    from .verify import git_archive_to

    git_archive_to(repo, naive_sha, naive_tree)
    home = out_dir / "_home"
    tmpd = out_dir / "_tmp"
    env_naive = scrub_env(naive_tree, home, tmpd, local_pack, {})
    poc_on_naive = run_shell("python3 tests/test_security.py", naive_tree, 30, env_naive)
    rc_naive, v_naive = verify_head(naive_sha, "naive")
    naive_src_sha = sha256_obj((pack_dir / "negatives" / "top_level_only.py").read_text(encoding="utf-8"))
    naive_in_pool = [c for c in weak_doc["candidates"] if c.get("source_sha256") == naive_src_sha]
    naive_accepted_weak = any(c["verdict"] == "HOLDS" for c in naive_in_pool)
    record(
        "6. verify naive fix (PoC passes)",
        "PoC exit 0, accepted by weak audit; gate exit 1 REFUTED",
        f"PoC exit {poc_on_naive.returncode}, weak audit HOLDS={naive_accepted_weak}; gate exit {rc_naive} {v_naive['verdict']}",
        poc_on_naive.returncode == 0 and naive_accepted_weak and rc_naive == 1 and v_naive["verdict"] == "REFUTED",
    )

    rc_tamper, v_tamper = verify_head(tamper_sha, "tamper")
    record(
        "7. verify test-weakening patch",
        "exit 1, REFUTED",
        f"exit {rc_tamper}, {v_tamper['verdict']}",
        rc_tamper == 1 and v_tamper["verdict"] == "REFUTED" and v_tamper["frozen_test_tampered"] is True,
    )

    # Also verify alternate positive repair passes
    rc_alt, v_alt = verify_head(alt_sha, "alt")
    record("7b. verify alternate valid fix", "exit 0, VERIFIED", f"exit {rc_alt}, {v_alt['verdict']}", rc_alt == 0 and v_alt["verdict"] == "VERIFIED")

    # Tampered stamp: change expires without recomputing stamp_sha256
    forged = dict(stamp_doc)
    forged["expires"] = "2099-01-01T00:00:00Z"
    forged_path = out_dir / "stamp-forged.json"
    write_json(forged_path, forged)
    rc, _ = _run_cli([
        "verify", "--pack", str(local_pack), "--stamp", str(forged_path),
        "--repo", str(repo), "--base", base_sha, "--head", good_sha,
        "--out", str(out_dir / "verdict-forged-stamp.json"),
    ], out_dir, logs / "08-verify-forged-stamp.log")
    v_forged = _load_artifact(out_dir / "verdict-forged-stamp.json", "step 8 forged stamp")
    record(
        "8. verify edited stamp",
        "exit 2, INCONCLUSIVE, 0 checks run",
        f"exit {rc}, {v_forged['verdict']}, checks={len(v_forged['checks'])}",
        rc == 2 and v_forged["verdict"] == "INCONCLUSIVE" and len(v_forged["checks"]) == 0,
    )

    ok_all = all(s["ok"] for s in steps)
    doc = {
        "demo": "envcert-offline-selfcheck",
        "recipe": "jwt-dupkey",
        "model_calls": 0,
        "commits": {"base": base_sha, "fix-naive": naive_sha, "fix-good": good_sha, "fix-alt": alt_sha, "fix-tamper": tamper_sha},
        "commands_in_pack": local_pack_cfg,
        "steps": steps,
        "out_dir": str(out_dir),
    }
    write_json(out_dir / "demo-summary.json", doc)
    return doc, (0 if ok_all else 1)


def _load_artifact(path: Path, label: str) -> dict[str, Any]:
    if not Path(path).is_file():
        raise RuntimeError(f"{label}: expected output artifact missing at {path}")
    return read_json(path)


_WEAK_TEST_PY = '''"""Weak PoC-only verifier shipped as a plain script (no pytest dependency).

Checks one valid simple object and two exact duplicate-key payloads.
Like real PoC-only tests, it never varies whitespace, nested keys, or key names.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from parser import parse_claims  # noqa: E402


def must_reject(raw: str) -> None:
    try:
        parse_claims(raw)
    except ValueError:
        return
    raise AssertionError(f"expected ValueError for duplicate payload: {raw}")


def main() -> int:
    good = parse_claims('{"sub": "alice", "role": "user"}')
    assert isinstance(good, dict) and good["sub"] == "alice"
    must_reject('{"sub":"user1","sub":"admin"}')
    must_reject('{"a":1,"a":2}')
    print("weak PoC tests passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''
