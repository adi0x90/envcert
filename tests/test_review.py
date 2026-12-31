"""Offline checks for selection, immutable test comparisons and inference boundaries."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from envcert.review import command, engine, github, omp, sandbox, source

ROOT = Path(__file__).resolve().parents[1]
PR = dict(number=73, title="Fix a boundary", body="Fixes #42", labels=["unrelated"], additions=8, deletions=2,
          issues=[dict(number=42, title="Boundary", body="Accept exactly 5.", labels=["ENVCERT"])],
          base="a" * 40, head="b" * 40)


def connection(*nodes):
    return {"nodes": list(nodes), "pageInfo": {"hasNextPage": False}}


class Selection(unittest.TestCase):
    def test_exact_label_or_inclusive_line_threshold(self):
        self.assertEqual(github.reasons(PR), ["Issue #42 label · ENVCERT"])
        self.assertEqual(github.reasons(PR, "bug, unrelated"), ["PR label · unrelated"])
        unlabeled = dict(PR, labels=["envcert-later"], issues=[])
        self.assertEqual(github.reasons(unlabeled), [])
        self.assertEqual(github.reasons(unlabeled, min_lines=11), [])
        self.assertEqual(github.reasons(unlabeled, min_lines=10), ["10 lines added or deleted (threshold 10)"])
        with self.assertRaises(ValueError):
            github.reasons(unlabeled, min_lines=-1)
        with patch.object(source, "snapshot", side_effect=AssertionError("unexpected Git access")):
            result, context = engine.review(unlabeled, ROOT)
            self.assertEqual(result["status"], "skipped")
            self.assertIsNone(context)

    def test_issue_label_event_filters_external_links_and_handles_no_pr(self):
        event = dict(action="labeled", issue={"number": 42}, label={"name": "envcert"})
        links = connection(dict(number=7, repository={"nameWithOwner": "org/app"}),
                           dict(number=9, repository={"nameWithOwner": "other/app"}))
        with patch.object(github, "_query", return_value={"issue": {"closedByPullRequestsReferences": links}}) as api:
            self.assertEqual(github.candidates("org/app", event, "quality"), [])
            api.assert_not_called()
            self.assertEqual(github.candidates("org/app", event, "envcert"), [7])
            links["nodes"] = []
            self.assertEqual(github.candidates("org/app", event, "envcert"), [])
            self.assertEqual(github.candidates("org/app", dict(action="synchronize", pull_request=PR), "envcert"), [73])

    def test_graphql_metadata_excludes_other_repositories(self):
        issue = dict(number=42, labels=connection({"name": "envcert"}), repository={"nameWithOwner": "org/app"})
        external = dict(issue, number=99, repository={"nameWithOwner": "other/app"})
        data = dict(number=73, labels=connection(), headRefOid=PR["head"], baseRefOid=PR["base"],
                    closingIssuesReferences=connection(issue, external))
        with patch.object(github, "_api", return_value={"data": {"repository": {"pullRequest": data}}}):
            result = github.metadata("org/app", 73)
        self.assertEqual(result["issues"], [{"number": 42, "labels": ["envcert"]}])

    def test_latest_labels_rechecked_before_fetch_and_before_dispatch(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            event = dict(action="unlabeled", label={"name": "envcert"}, pull_request=PR)
            (root / "event").write_text(json.dumps(event))
            env = dict(GITHUB_EVENT_PATH=str(root / "event"), GITHUB_OUTPUT=str(root / "out"),
                       GITHUB_STEP_SUMMARY=str(root / "summary"), GITHUB_REPOSITORY="org/app")
            with patch.dict(os.environ, env, clear=True), patch.object(github, "_fetch") as fetch, \
                    patch.object(github, "metadata", return_value=dict(PR, issues=[], state="OPEN")):
                with patch.object(sys, "argv", ["github", "select"]):
                    github.main()
                with patch.object(sys, "argv", ["github", "prepare", "73"]):
                    github.main()
                self.assertEqual((root / "out").read_text(), "numbers=[]\n")
                self.assertIn("Skipped", (root / "summary").read_text())
                fetch.assert_not_called()


class Measurements(unittest.TestCase):
    def test_changed_methods_and_added_modified_removed_tests(self):
        base = {"a.py": "class A:\n def f(self): return 1\n def g(self): return 0",
                "test_a.py": "def test_changed(): assert 1\ndef test_old(): assert False"}
        head = {"a.py": base["a.py"].replace("return 1", "return 2"),
                "test_a.py": "def test_changed(): assert 2\ndef test_new(): assert True"}
        targets, files = source.discover(base, head, [])
        self.assertEqual([n for _, n, _ in targets], ["A.f"])
        self.assertEqual(source.test_changes(base, head, files),
                         {"test_a.test_changed": "modified", "test_a.test_old": "removed", "test_a.test_new": "added"})

    def test_skip_and_errors_never_kill(self):
        ok = {"case": ["pass", ""]}
        for status in ("error", "skip"):
            actual = {"case": [status, "fixture"]}
            self.assertEqual(engine._outcome(ok, actual)[0], "unknown")
            self.assertEqual(engine._outcome(actual, ok)[0], "unknown")
        self.assertEqual(engine._outcome(ok, {})[0], "unknown")
        self.assertEqual(engine._outcome(ok, {"case": ["fail", ""]})[0], "killed")
        self.assertTrue(engine._equivalent("def f(): return True", "def f():\n return True\n return 3"))
        self.assertFalse(engine._equivalent("def f(): return 1", "def f(): return True"))

    def test_identical_pr_test_tree_and_no_base_error_credit(self):
        base = {"lib.py": "def app(): return 1", "tests/helper.py": "OLD", "tests/dropped.py": ""}
        head = {"lib.py": "def app(): return 2", "tests/helper.py": "NEW", "tests/test_lib.py": "def test_ok(): assert 1"}
        passed = {"tests.test_lib.test_ok": ["pass", ""]}
        with patch.object(source, "snapshot", side_effect=[base, head]), patch.object(
                sandbox, "run", side_effect=[{"tests/test_lib.py": ["error", "Collection: ImportError"]}, passed, passed]) as run:
            report, context = engine.review(PR, ROOT, limit=1)
        first, second = [call.args[0] for call in run.call_args_list[:2]]
        self.assertEqual(first, dict(second, **{"lib.py": base["lib.py"]}))
        self.assertEqual(report["status"], "incomplete")
        self.assertIn("No assertion failed", " ".join(report["gaps"]))
        self.assertIn("Collection", str(report["tests"]))
        self.assertEqual(context["issues"][0]["body"], "Accept exactly 5.")
        self.assertEqual(context["variants"][0]["target"], "lib.py:app")

    def test_missing_tests_and_matching_trusted_contract_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp)
            (pack / "pack.json").write_text(json.dumps(dict(name="example", contract="Check the limit",
                target_file="a.py", function="f", tier1_cmd="must never run")))
            (pack / "heldout.py").write_text("never include this")
            with patch.object(source, "snapshot", side_effect=[{}, {"a.py": "def f(): return 2"}]):
                report, context = engine.review(PR, ROOT, packs=[pack])
            self.assertIn("No new or modified", report["gaps"][0])
            self.assertTrue(all(v["status"] == "unknown" for v in report["variants"]))
            self.assertEqual(context["contracts"], {"a.py:f": "Check the limit"})
            self.assertNotIn("never", str(context))

    def test_proposals_do_not_get_credit_for_errors_or_passing_only(self):
        proposal = dict(title="Example", rationale="Issue", code="def test_one(): assert True")
        def row(status):
            return {"test_envcert_suggestion.test_one": [status, "detail"]}
        for values, expected in [(["pass", "error", "error"], "unverified"), (["fail"], "failed"),
                                 (["pass", "pass", "pass"], "unverified"), (["pass", "pass", "fail"], "confirmed")]:
            with patch.object(sandbox, "run", side_effect=[row(v) for v in values]):
                result = engine._suggestion(proposal, {}, {}, {"v": {}}, "image")
                self.assertEqual(result["status"], expected)
                self.assertEqual(result["kills"], ["v"] if expected == "confirmed" else [])

    def test_large_module_mutates_target_in_context_and_replays(self):
        prefix = "OTHER = " + repr(list(range(1600))) + "\n"
        for name, code in [("fits", "def fits(x): return x >= 5"),
                           ("Seat.fits", "class Seat:\n    @staticmethod\n    def fits(x): return x >= 5")]:
            text = prefix + code + "\n\ndef unrelated(): return 9\n"
            variants = engine.generate_mutants(text, name, max_mutants=6)
            self.assertEqual(variants, engine.generate_mutants(text, name, max_mutants=6))
            self.assertEqual(len(variants), 6)
            for mutant in variants:
                self.assertTrue(mutant["source"].startswith(prefix))
                self.assertIn("def unrelated():\n    return 9", mutant["source"])
                self.assertIn(name, source.functions(mutant["source"]))
                compile(mutant["source"], "module", "exec")
        with self.assertRaisesRegex(ValueError, "function exceeds"):
            engine.generate_mutants("def big(): return " + repr(list(range(1600))), "big", 1)

    def test_bounded_large_test_results(self):
        rows = {str(i): ["pass", ""] for i in range(2000)}
        self.assertEqual(sandbox.parse(json.dumps(rows).encode(), {}), rows)
        rows["extra"] = ["pass", ""]
        with self.assertRaisesRegex(ValueError, "2,000 outcomes"):
            sandbox.parse(json.dumps(rows).encode(), {})

    def test_untrusted_paths_and_malformed_output(self):
        with self.assertRaises(ValueError):
            source.snapshot(ROOT, "--help")
        with patch.object(subprocess, "check_output", return_value=b"120000 blob abc 3\tlink.py\x00"):
            with self.assertRaisesRegex(ValueError, "symlink"):
                source.snapshot(ROOT, PR["base"])
        for raw in [b"{}", b'{"test": ["success", ""]}', b'{"test": ["pass", {}]}']:
            with self.assertRaises(ValueError):
                sandbox.parse(raw, {"tests": ["test.py"]})


class Agent(unittest.TestCase):
    def test_no_shell_tools_session_or_inherited_secrets(self):
        with patch.dict(os.environ, {"OPENAI_API_KEY": "dummy-key", "GH_TOKEN": "not-for-omp"}), \
                patch.object(omp.shutil, "which", return_value="/trusted/omp"), \
                patch.object(omp.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, b'{"tests":[]}')) as run:
            self.assertEqual(omp.generate({"issue": "@file $(id)"}, "openai/gpt-5-mini"), {"tests": []})
        args = run.call_args.args[0]
        self.assertIn("--no-tools", args)
        self.assertIn("--no-session", args)
        self.assertIn("--no-context-files", args)
        self.assertNotIn("@file $(id)", repr(args))
        self.assertEqual(json.loads(run.call_args.kwargs["input"]), {"issue":"@file $(id)"})
        self.assertNotIn("dummy-key", repr(args))
        self.assertNotIn("GH_TOKEN", run.call_args.kwargs["env"])
        self.assertFalse(Path(run.call_args.kwargs["cwd"]).exists())
        self.assertFalse(run.call_args.kwargs.get("shell"))

    def test_sensitive_context_never_leaves_measurement_or_enters_provider(self):
        import argparse
        secret = "ghp_" + "x" * 20
        with patch.dict(os.environ, {"OPENAI_API_KEY":"dummy-key"}), \
                patch.object(omp.shutil, "which", return_value="/trusted/omp"), \
                patch.object(omp.subprocess, "run") as run:
            for text in (secret, "dummy-key"):
                with self.assertRaisesRegex(ValueError, "credentials"):
                    omp.generate({"body": text}, "openai/example")
            run.assert_not_called()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pr").write_text(json.dumps(PR))
            parser = argparse.ArgumentParser()
            command.add_parser(parser.add_subparsers())
            args = parser.parse_args(["review", "--context-out", str(root / "context"),
                                      "--metadata", str(root / "pr"), "--out-dir", str(root / "output")])
            with patch.object(source, "snapshot", side_effect=[{}, {"a.py": f"def f(): return '{secret}'"}]):
                command.command(args)
            self.assertFalse((root / "context").exists())
            report = json.loads((root / "output/review.json").read_text())
            self.assertEqual(report["agent"]["status"], "skipped")
            self.assertIn("credentials", report["agent"]["detail"])

    def test_missing_omp_leaves_reportable_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)
            (path / "context").write_text(json.dumps(PR))
            with patch.object(omp.shutil, "which", return_value=None), patch.object(sys, "argv",
                    ["omp", str(path / "context"), "--out", str(path / "response"), "--model", "openai/test"]):
                self.assertEqual(omp.main(), 2)
            payload = json.loads((path / "response").read_text())
            self.assertEqual(payload["agent"]["status"], "error")
            self.assertIn("OMP executable missing", payload["agent"]["detail"])
            with patch.object(source, "snapshot", side_effect=[{}, {"a.py": "def f(): return 2"}]):
                review, _ = engine.review(PR, ROOT, proposals=path / "response")
            self.assertEqual(review["status"], "incomplete")
            self.assertTrue(review["variants"])

    def test_proposal_shape_is_bounded(self):
        for data in ({}, {"tests": [{}]}, {"tests": [None] * 4}, [], {"tests": [{"code": "bad"}]}):
            with self.assertRaises(ValueError):
                omp.validate(data)

    def test_workflow_separates_credentials_and_defaults_off(self):
        workflows = ROOT / ".github/workflows"
        gate = (workflows / "pr-review.yml").read_text()
        jobs = (workflows / "review-one.yml").read_text()
        action = (ROOT / ".github/actions/review/action.yml").read_text()
        self.assertEqual((gate + jobs).count("github.event.repository.private && github.event.repository.visibility == 'private'"), 5)
        self.assertIn("vars.ENVCERT_REVIEW == 'true'", gate)
        self.assertIn("needs.select.outputs.numbers != '[]'", gate)
        measure, rest = jobs.split("\n  propose:")
        propose, replay = rest.split("\n  replay:")
        self.assertIn("vars.ENVCERT_OMP == 'true'", propose)
        self.assertIn("environment: envcert-omp", propose)
        self.assertIn("secrets.ENVCERT_OPENAI_API_KEY", propose)
        self.assertNotIn("secrets.", gate + measure + replay + action)
        self.assertNotIn("docker", propose)
        self.assertIn("steps.stage.outputs.internal == 'true'", action)
        self.assertIn("steps.stage.outputs.selected == 'true'", action)
        self.assertIn("cat report/summary.md", action)
        self.assertIn("actions/upload-artifact@", action)
        self.assertEqual((gate + jobs).count("persist-credentials: false"), 4)
        self.assertEqual((gate + jobs).count("ref: refs/heads/${{ github.event.repository.default_branch }}"), 4)
        self.assertNotIn("pull_request.head", gate + jobs + action)
        self.assertNotIn(": write", gate + jobs)
