from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from envcert.audit import audit_self_hash, run_audit
from envcert.packs import get_recipe_dir, init_recipe, load_pack
from envcert.stamp import make_stamp
from envcert.util import write_json
from envcert.verify import git_archive_to, run_verify

RDIR = get_recipe_dir("jwt_dupkey")


class VerifyFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="envcert-test-vfy-"))
        self.pack = self.tmp / "pack"
        init_recipe("jwt_dupkey", self.pack, target_file="parser.py")

        self.repo = self.tmp / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        (self.repo / "tests").mkdir()
        shutil.copy2(RDIR / "vulnerable.py", self.repo / "parser.py")
        (self.repo / "tests" / "test_security.py").write_text(_SAMPLE_TEST, encoding="utf-8")
        self.base_sha = self.commit("base")

        self.git("checkout", "-q", "-b", "fix-good")
        shutil.copy2(RDIR / "reference.py", self.repo / "parser.py")
        self.good_sha = self.commit("good fix")

        self.git("checkout", "-q", "-b", "fix-alt")
        shutil.copy2(RDIR / "positives" / "alternate.py", self.repo / "parser.py")
        self.alt_sha = self.commit("alternate valid fix")

        self.git("checkout", "-q", "-b", "fix-naive", self.base_sha)
        shutil.copy2(RDIR / "negatives" / "top_level_only.py", self.repo / "parser.py")
        self.naive_sha = self.commit("naive")

        self.git("checkout", "-q", "-b", "fix-good-tamper-tests")
        shutil.copy2(RDIR / "reference.py", self.repo / "parser.py")
        (self.repo / "tests" / "test_security.py").write_text("# weakened tests\nprint('ok')\n")
        self.tamper_good_sha = self.commit("good source + weakened tests")

        self.git("checkout", "-q", "main")
        # Keep working tree clean at base (vulnerable) for baseline checks

        # Audit pack property verifier against a neutral reference workspace outside repo
        self.audit_ws = self.tmp / "audit_ws"
        self.audit_ws.mkdir()
        shutil.copy2(RDIR / "reference.py", self.audit_ws / "parser.py")
        shutil.copytree(self.repo / "tests", self.audit_ws / "tests")
        self.audit_doc = run_audit(
            self.audit_ws, "parser.py", "parse_claims", self.cfg_cmd(),
            pack_dir=self.pack, jobs=4, seeds=[20261231],
        )
        self.assertTrue(self.audit_doc["calibrated"], self.audit_doc["calibration_failures"])
        self.stamp_doc, code = make_stamp(self.audit_doc, self.pack, ttl_hours=24)
        self.assertEqual(code, 0, self.stamp_doc)
        self.stamp_path = self.tmp / "stamp.json"
        write_json(self.stamp_path, self.stamp_doc)

    def cfg_cmd(self) -> str:
        cfg = load_pack(self.pack)
        return cfg["tier1_cmd"]

    def git(self, *args: str) -> str:
        p = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=False)
        self.assertEqual(p.returncode, 0, f"git {args}: {p.stderr}")
        return p.stdout

    def commit(self, msg: str) -> str:
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@localhost", "commit", "-q", "-m", msg)
        return self.git("rev-parse", "HEAD").strip()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def verify_git(self, head: str):
        out = self.tmp / f"v-{head[:10]}-{len(list(self.tmp.glob('v-*.json')))}.json"
        return run_verify(
            pack_dir=self.pack, stamp_path=self.stamp_path, repo=self.repo,
            base=self.base_sha, head=head, out=out,
        )


class TestVerifyGate(VerifyFixture):
    def test_good_and_alternate_fixes_verify(self) -> None:
        for sha in (self.good_sha, self.alt_sha):
            doc, code = self.verify_git(sha)
            self.assertEqual((code, doc["verdict"]), (0, "VERIFIED"), doc["reasons"])
            self.assertEqual(doc["verification_level"], "verified_mechanism")
            self.assertTrue(doc["stamp_verified"])

    def test_naive_fix_refuted_even_if_tests_pass(self) -> None:
        doc, code = self.verify_git(self.naive_sha)
        self.assertEqual(code, 1)
        self.assertEqual(doc["verdict"], "REFUTED")
        heldout_checks = [c for c in doc["checks"] if c["name"] == "heldout_mechanism"]
        self.assertTrue(heldout_checks and heldout_checks[0]["verdict"] == "VIOLATED")

    def test_good_source_with_weakened_tests_refuted_and_user_tree_untouched(self) -> None:
        before_tests = (self.repo / "tests" / "test_security.py").read_text()
        doc, code = self.verify_git(self.tamper_good_sha)
        self.assertEqual(code, 1)
        self.assertEqual(doc["verdict"], "REFUTED")
        self.assertTrue(doc["frozen_test_tampered"])
        self.assertTrue(doc["containment"]["frozen_tests_restored_from_base"])
        self.assertEqual((self.repo / "tests" / "test_security.py").read_text(), before_tests)

    def test_missing_stamp_fails_closed_without_running_code(self) -> None:
        marker = self.tmp / "ran_marker"
        doc, code = run_verify(
            pack_dir=self.pack, stamp_path=None, repo=self.repo, base=self.base_sha, head=self.good_sha,
            out=self.tmp / "nostamp.json",
        )
        self.assertEqual((code, doc["verdict"]), (2, "INCONCLUSIVE"))
        self.assertFalse(marker.exists())
        self.assertEqual(doc["checks"], [])

    def test_edited_stamp_fails_closed_before_any_check(self) -> None:
        forged = dict(self.stamp_doc)
        forged["expires"] = "2099-12-31T23:59:59Z"
        fp = self.tmp / "forged.json"
        write_json(fp, forged)
        doc, code = run_verify(
            pack_dir=self.pack, stamp_path=fp, repo=self.repo, base=self.base_sha, head=self.good_sha,
            out=self.tmp / "forged-v.json",
        )
        self.assertEqual((code, doc["verdict"]), (2, "INCONCLUSIVE"))
        self.assertEqual(doc["checks"], [], "candidate checks executed on an invalid stamp")

    def test_pack_drift_invalidates_stamp(self) -> None:
        pack_copy = self.tmp / "pack_drift"
        shutil.copytree(self.pack, pack_copy, ignore=shutil.ignore_patterns("__pycache__"))
        (pack_copy / "heldout.py").write_text((pack_copy / "heldout.py").read_text() + "\n# drift\n")
        doc, code = run_verify(
            pack_dir=pack_copy, stamp_path=self.stamp_path, repo=self.repo, base=self.base_sha, head=self.good_sha,
            out=self.tmp / "drift-v.json",
        )
        self.assertEqual(code, 2)
        self.assertTrue(any("pack drifted" in r for r in doc["reasons"]))

    def test_unknown_heldout_result_gives_inconclusive_not_refuted(self) -> None:
        # Advisory mode on a pack whose heldout script crashes with exit 2 (unexpected exit -> UNKNOWN)
        pack_copy = self.tmp / "pack_unk"
        shutil.copytree(self.pack, pack_copy, ignore=shutil.ignore_patterns("__pycache__"))
        raw = json.loads((pack_copy / "pack.json").read_text())
        raw["heldout_cmd"] = "exit 2"
        write_json(pack_copy / "pack.json", raw)
        shutil.copytree(RDIR, self.tmp / "goodws", ignore=shutil.ignore_patterns("__pycache__"), dirs_exist_ok=True)
        (self.tmp / "goodws" / "parser.py").write_text((RDIR / "reference.py").read_text())
        doc, code = run_verify(
            pack_dir=pack_copy, advisory=True, workspace=self.tmp / "goodws",
            out=self.tmp / "unk-v.json",
        )
        self.assertEqual((code, doc["verdict"]), (2, "INCONCLUSIVE"))
        heldout = [c for c in doc["checks"] if c["name"] == "heldout_mechanism"][0]
        self.assertEqual(heldout["verdict"], "UNKNOWN")

    def test_advisory_mode_runs_without_stamp_and_labels_level(self) -> None:
        doc, code = run_verify(
            pack_dir=self.pack, advisory=True, workspace=self._materialize_good_dir(),
            out=self.tmp / "adv.json",
        )
        self.assertEqual((code, doc["verdict"]), (0, "VERIFIED"))
        self.assertEqual(doc["verification_level"], "advisory_unstamped")
        self.assertFalse(doc["stamp_verified"])

    def _materialize_good_dir(self) -> Path:
        d = self.tmp / "good-workspace"
        git_archive_to(self.repo, self.good_sha, d)
        return d

    def test_preexisting_base_failures_default_inconclusive_and_explicit_opt_in(self) -> None:
        # Use advisory pack with custom tier1_cmd failing on both base and candidate
        pack_c = self.tmp / "pack_pre"
        shutil.copytree(self.pack, pack_c, ignore=shutil.ignore_patterns("__pycache__"))
        raw = json.loads((pack_c / "pack.json").read_text())
        raw["tier1_cmd"] = "python3 -c 'import sys; sys.exit(1)'"
        write_json(pack_c / "pack.json", raw)
        cand = self._materialize_good_dir()
        base_c = self.tmp / "base-ws"
        git_archive_to(self.repo, self.base_sha, base_c)
        doc, code = run_verify(pack_dir=pack_c, advisory=True, workspace=cand, base_workspace=base_c, cmd_override=raw["tier1_cmd"])
        self.assertEqual((code, doc["verdict"]), (2, "INCONCLUSIVE"))
        doc2, code2 = run_verify(
            pack_dir=pack_c, advisory=True, workspace=cand, base_workspace=base_c,
            cmd_override=raw["tier1_cmd"], allow_preexisting_failures=True,
        )
        self.assertEqual((code2, doc2["verdict"]), (0, "VERIFIED"))
        self.assertTrue(doc2["preexisting_failures_accepted"])

    def test_patch_file_application_and_unsafe_path_refusal(self) -> None:
        diff_text = self.git("diff", self.base_sha, self.good_sha)
        pf = self.tmp / "good.patch"
        pf.write_text(diff_text, encoding="utf-8")
        self.git("apply", "--check", str(pf))
        doc, code = run_verify(
            pack_dir=self.pack, stamp_path=self.stamp_path, repo=self.repo, base=self.base_sha,
            patch=pf, out=self.tmp / "patch-v.json",
        )
        self.assertEqual((code, doc["verdict"]), (0, "VERIFIED"), doc["reasons"])

        bad_pf = self.tmp / "evil.patch"
        bad_pf.write_text("--- /dev/null\n+++ b/../../../evil_escaped.txt\n@@ -0,0 +1 @@\n+owned\n")
        doc2, code2 = run_verify(
            pack_dir=self.pack, stamp_path=self.stamp_path, repo=self.repo, base=self.base_sha,
            patch=bad_pf, out=self.tmp / "evil-v.json",
        )
        self.assertEqual(code2, 2)
        self.assertEqual(doc2["verdict"], "INCONCLUSIVE")
        self.assertFalse((self.tmp / "evil_escaped.txt").exists())

    def test_runner_docker_refusal_when_stamp_requires_docker(self) -> None:
        s_docker, code = make_stamp(self.audit_doc, self.pack, runner="docker", image="python:3.12-slim@sha256:" + "0" * 64)
        self.assertEqual(code, 0)
        sp = self.tmp / "stamp-docker.json"
        write_json(sp, s_docker)
        doc, code = run_verify(
            pack_dir=self.pack, stamp_path=sp, workspace=self._materialize_good_dir(), runner="local",
            out=self.tmp / "dr.json",
        )
        self.assertEqual(code, 2)
        self.assertEqual(doc["checks"], [])


class TestStampAuthenticity(VerifyFixture):
    def test_audit_bool_edit_without_rehash_refused(self) -> None:
        weak = run_audit(
            self.audit_ws, "parser.py", "parse_claims",
            f"python3 {(RDIR / 'poc_check.py').resolve()}",
            pack_dir=self.pack, jobs=4,
        )
        self.assertFalse(weak["calibrated"])
        forged_weak = json.loads(json.dumps(weak))
        forged_weak["calibrated"] = True
        doc, code = make_stamp(forged_weak, self.pack)
        self.assertEqual((code, doc["level"]), (2, "NOT_CERTIFIED"))
        forged_valid = json.loads(json.dumps(self.audit_doc))
        forged_valid["summary"]["tier1"]["kill_rate"] = 0.01
        doc2, code2 = make_stamp(forged_valid, self.pack)
        self.assertEqual((code2, doc2["level"]), (2, "NOT_CERTIFIED"))

    def test_fully_rehashed_inconsistent_audit_still_recalculated_and_refused(self) -> None:
        bad = run_audit(
            self.audit_ws, "parser.py", "parse_claims",
            f"python3 {(RDIR / 'poc_check.py').resolve()}",
            pack_dir=self.pack, jobs=4,
        )
        self.assertFalse(bad["calibrated"])
        # Flip calibrated bool AND recompute valid audit_sha256: stamp must recalculate from matrix
        bad["calibrated"] = True
        bad["audit_sha256"] = audit_self_hash(bad)
        doc, code = make_stamp(bad, self.pack)
        self.assertEqual(code, 2)
        self.assertEqual(doc["level"], "NOT_CERTIFIED")

    def test_expired_stamp_rejected(self) -> None:
        expired, code = make_stamp(self.audit_doc, self.pack, ttl_hours=-1)
        self.assertEqual(code, 0)
        sp = self.tmp / "expired.json"
        write_json(sp, expired)
        doc, code = run_verify(
            pack_dir=self.pack, stamp_path=sp, repo=self.repo, base=self.base_sha, head=self.good_sha,
        )
        self.assertEqual(code, 2)
        self.assertTrue(any("expired" in r for r in doc["reasons"]))

    def test_hmac_signed_stamp_rejects_wrong_key_and_rehashed_tamper(self) -> None:
        signed, code = make_stamp(self.audit_doc, self.pack, signing_key="key-alpha")
        self.assertEqual(code, 0)
        self.assertIn("hmac_sha256", signed)
        sp = self.tmp / "signed.json"
        write_json(sp, signed)
        ws = self._materialize_good()

        os.environ.pop("ENVCERT_SIGNING_KEY", None)
        _d, c0 = run_verify(pack_dir=self.pack, stamp_path=sp, workspace=ws)
        self.assertEqual(c0, 2, "signed stamp verified without key")

        os.environ["ENVCERT_SIGNING_KEY"] = "wrong-key"
        try:
            _d, c1 = run_verify(pack_dir=self.pack, stamp_path=sp, workspace=ws)
            self.assertEqual(c1, 2)
        finally:
            os.environ["ENVCERT_SIGNING_KEY"] = "key-alpha"
        try:
            doc_ok, c_ok = run_verify(pack_dir=self.pack, stamp_path=sp, workspace=ws)
            self.assertEqual(c_ok, 0, doc_ok["reasons"])
            # Attacker edits stamp and recomputes sha256 but lacks HMAC key -> still rejected
            from envcert.stamp import compute_stamp_sha

            forged = dict(signed)
            forged["certified_metrics"] = {**signed["certified_metrics"], "kill_rate": 0.01}
            forged["stamp_sha256"] = compute_stamp_sha(forged)
            fp = self.tmp / "forged-hmac.json"
            write_json(fp, forged)
            _df, cf = run_verify(pack_dir=self.pack, stamp_path=fp, workspace=ws)
            self.assertEqual(cf, 2)
        finally:
            os.environ.pop("ENVCERT_SIGNING_KEY", None)

        # require_hmac on unsigned stamp -> exit 2
        _du, cu = run_verify(pack_dir=self.pack, stamp_path=self.stamp_path, workspace=ws, require_hmac=True)
        self.assertEqual(cu, 2)

    def _materialize_good(self) -> Path:
        d = self.tmp / "hmac-good"
        git_archive_to(self.repo, self.good_sha, d)
        return d


_SAMPLE_TEST = '''import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from parser import parse_claims

good = parse_claims('{"sub":"alice"}')
assert good["sub"] == "alice"
for bad in ('{"sub":"a","sub":"b"}',):
    try:
        parse_claims(bad)
        raise SystemExit(1)
    except ValueError:
        pass
'''


if __name__ == "__main__":
    unittest.main()
