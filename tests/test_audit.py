from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from envcert.audit import audit_self_hash, run_audit
from envcert.packs import check_pack_integrity, get_recipe_dir, load_pack
from envcert.runner import RunnerConfig, build_docker_command, run_verifier
from envcert.stats import HOLDS, UNKNOWN, VIOLATED


class TestRunnerExitMapping(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="envcert-test-runner-"))
        (self.tmp / "target.py").write_text("def f():\n    return 1\n")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_cmd(self, cmd: str, timeout: float = 5.0, require_net: bool = False):
        return run_verifier(cmd, self.tmp, RunnerConfig(timeout_s=timeout, target_file="target.py", require_network_isolation=require_net))

    def test_exit_code_mapping(self) -> None:
        self.assertEqual(self.run_cmd("exit 0")["verdict"], HOLDS)
        self.assertEqual(self.run_cmd("exit 1")["verdict"], VIOLATED)
        r2 = self.run_cmd("exit 2")
        self.assertEqual(r2["verdict"], UNKNOWN)
        self.assertEqual(r2["error_kind"], "unexpected_exit_code_2")
        r127 = self.run_cmd("definitely_missing_binary_envcert_xyz")
        self.assertEqual(r127["verdict"], UNKNOWN)
        self.assertEqual(r127["returncode"], 127)

    def test_timeout_is_unknown_not_kill(self) -> None:
        r = self.run_cmd("sleep 3", timeout=0.3)
        self.assertEqual(r["verdict"], UNKNOWN)
        self.assertTrue(r["timed_out"])

    def test_local_runner_never_claims_network_isolation_and_refuses_when_required(self) -> None:
        marker = self.tmp / "should_not_exist.txt"
        r = self.run_cmd(f"touch {marker}", require_net=True)
        self.assertEqual(r["verdict"], UNKNOWN)
        self.assertEqual(r["error_kind"], "containment_unavailable")
        self.assertFalse(r["network_isolated"])
        self.assertFalse(marker.exists(), "command ran even though containment requirement could not be met")

    def test_docker_unavailable_never_falls_back_to_local(self) -> None:
        from envcert.util import docker_available

        ok, _detail = docker_available()
        if ok:
            self.skipTest("docker daemon running on this host; unavailable-path test skipped")
        marker = self.tmp / "local_fallback_marker.txt"
        r = run_verifier(
            f"touch {marker} && exit 0", self.tmp,
            RunnerConfig(runner="docker", target_file="target.py"),
        )
        self.assertEqual(r["verdict"], UNKNOWN)
        self.assertEqual(r["error_kind"], "containment_unavailable")
        self.assertFalse(marker.exists(), "docker failure silently fell back to local execution")

    def test_scrubbed_env_does_not_leak_parent_secrets(self) -> None:
        os.environ["ENVCERT_TEST_FAKE_SECRET_KEY"] = "super-secret-value-123"
        try:
            r = run_verifier(
                "python3 -c 'import os; print(os.environ.get(\"ENVCERT_TEST_FAKE_SECRET_KEY\", \"ABSENT\"))'",
                self.tmp, RunnerConfig(),
            )
            self.assertIn("ABSENT", r["stdout"])
            self.assertNotIn("super-secret-value-123", r["stdout"] + r["stderr"])
        finally:
            os.environ.pop("ENVCERT_TEST_FAKE_SECRET_KEY", None)

    def test_docker_argv_is_networkless_and_readonly(self) -> None:
        argv = build_docker_command("python3 check.py", "python:3.12-slim", Path("/tmp/w"), Path("/tmp/p"), "target.py", "f")
        self.assertIn("--network", argv)
        self.assertEqual(argv[argv.index("--network") + 1], "none")
        self.assertIn("--read-only", argv)
        self.assertIn("--cap-drop", argv)
        joined = " ".join(argv)
        self.assertIn("/work:ro", joined)
        self.assertIn("/pack:ro", joined)


class TestBuiltinRecipesAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="envcert-test-audit-"))
        self.ws = self.tmp / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_all_builtin_recipes_property_verifier_calibrates(self) -> None:
        for rdir in sorted(Path(get_recipe_dir("jwt_dupkey")).parent.iterdir()):
            if not (rdir / "recipe.json").is_file():
                continue
            with self.subTest(recipe=rdir.name):
                cfg = load_pack(rdir)
                shutil.copy2(rdir / "reference.py", self.ws / cfg["target_file"])
                doc = run_audit(
                    self.ws, cfg["target_file"], cfg["function"], cfg["tier1_cmd"],
                    pack_dir=rdir, jobs=4, seeds=[20261231],
                )
                self.assertTrue(doc["calibrated"], msg=f"{rdir.name} failed: {doc['calibration_failures']}")
                self.assertEqual(doc["summary"]["tier1"]["false_rejects"], 0)
                self.assertEqual(doc["summary"]["tier1"]["unknown_valid"], 0)
                self.assertEqual(doc["audit_sha256"], audit_self_hash(doc))
                self.assertEqual(len(doc["candidates"]) > 0, True)

    def test_weak_poc_verifier_fails_calibration_with_surviving_bypasses(self) -> None:
        rdir = get_recipe_dir("jwt_dupkey")
        cfg = load_pack(rdir)
        shutil.copy2(rdir / "reference.py", self.ws / cfg["target_file"])
        doc = run_audit(
            self.ws, cfg["target_file"], cfg["function"],
            f"python3 {(rdir / 'poc_check.py').resolve()}",
            pack_dir=rdir, jobs=4, seeds=[20261231],
        )
        self.assertFalse(doc["calibrated"])
        self.assertEqual(doc["summary"]["tier1"]["false_rejects"], 0)
        self.assertGreater(doc["summary"]["tier1"]["false_accepts"], 0)
        user_neg_surv = [c for c in doc["surviving_negative_controls"] if c["family"] == "user_negative"]
        self.assertGreaterEqual(len(user_neg_surv), 2)
        fa = doc["summary"]["paired_t1_t2"]["false_accept_given_t1_pass"]
        self.assertGreater(fa["numerator"], 0)

    def test_crashing_verifier_cannot_fake_high_kill_rate(self) -> None:
        rdir = get_recipe_dir("jwt_dupkey")
        cfg = load_pack(rdir)
        shutil.copy2(rdir / "reference.py", self.ws / cfg["target_file"])
        # Mimics pytest exit 2 (interrupted/usage error) on every run: must be UNKNOWN, not VIOLATED
        doc = run_audit(
            self.ws, cfg["target_file"], cfg["function"], "exit 2",
            pack_dir=rdir, jobs=4, max_mutants=8,
        )
        s = doc["summary"]["tier1"]
        self.assertEqual(s["kills"], 0)
        self.assertEqual(s["kill_rate"], 0.0)
        self.assertFalse(doc["calibrated"])
        self.assertTrue(s["unknown_bad"] >= 8)

    def test_cli_policy_overrides_cannot_relax_pack_minimums(self) -> None:
        rdir = get_recipe_dir("jwt_dupkey")
        cfg = load_pack(rdir)
        shutil.copy2(rdir / "reference.py", self.ws / cfg["target_file"])
        doc = run_audit(
            self.ws, cfg["target_file"], cfg["function"],
            f"python3 {(rdir / 'poc_check.py').resolve()}",
            pack_dir=rdir, jobs=4,
            policy_overrides={"min_kill_rate": 0.0, "min_bad_controls": 0, "min_valid_controls": 0},
        )
        self.assertEqual(doc["policy"]["min_kill_rate"], cfg["policy"]["min_kill_rate"])
        self.assertFalse(doc["calibrated"])

    def test_pack_inside_workspace_is_rejected_as_leak(self) -> None:
        rdir = get_recipe_dir("jwt_dupkey")
        cfg = load_pack(rdir)
        shutil.copy2(rdir / "reference.py", self.ws / cfg["target_file"])
        inner_pack = self.ws / "pack"
        shutil.copytree(rdir, inner_pack, ignore=shutil.ignore_patterns("__pycache__"))
        chk = check_pack_integrity(inner_pack, self.ws)
        self.assertFalse(chk["passed"])
        self.assertFalse(chk["pack_outside_workspace"])
        doc = run_audit(
            self.ws, cfg["target_file"], cfg["function"], cfg["tier1_cmd"],
            pack_dir=inner_pack, max_mutants=8, jobs=4,
        )
        self.assertFalse(doc["calibrated"])

    def test_host_path_and_conflict_markers_flagged(self) -> None:
        rdir = get_recipe_dir("jwt_dupkey")
        pack_copy = self.tmp / "pack_leak"
        shutil.copytree(rdir, pack_copy, ignore=shutil.ignore_patterns("__pycache__"))
        (pack_copy / "reference.py").write_text("# built in /Users/someone/laptop\n" + (pack_copy / "reference.py").read_text())
        chk = check_pack_integrity(pack_copy, None)
        self.assertFalse(chk["passed"])
        self.assertTrue(any("/Users/" in f for f in chk["failures"]))

    def test_non_python_target_with_max_mutants_zero_uses_file_controls(self) -> None:
        # Target is a non-Python file; verifier greps content. Mutants disabled via max_mutants=0.
        (self.ws / "rules.conf").write_text("deny duplicate_keys\n")
        ctrl_dir = self.tmp / "controls"
        ctrl_dir.mkdir()
        good = ctrl_dir / "good.conf"
        good.write_text("deny duplicate_keys\nmode strict\n")
        bad = ctrl_dir / "bad.conf"
        bad.write_text("# disabled\n")
        doc = run_audit(
            self.ws, "rules.conf", "unused_non_python_func",
            "grep -q '^deny duplicate_keys' rules.conf",
            max_mutants=0,
            positive_paths=[str(good)],
            negative_paths=[str(bad)],
            policy_overrides={"min_kill_rate": 0.5, "min_bad_controls": 1, "min_valid_controls": 1},
        )
        self.assertEqual(doc["summary"]["tier1"]["n_bad"], 1)
        self.assertEqual(doc["summary"]["tier1"]["n_valid"], 1)
        self.assertTrue(doc["calibrated"], doc["calibration_failures"])


if __name__ == "__main__":
    unittest.main()
