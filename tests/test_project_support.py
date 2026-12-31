"""Project-scoped Docker inputs. Set ENVCERT_TEST_PYTEST_IMAGE to run with a local image."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

from envcert.dashboard import github, history, local_omp, project, test_pr
from envcert.dashboard.store import Store
from envcert.review import engine, sandbox, source
from test_dashboard_test_pr import NAME, Remote


class TestProjectSupport(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.profile = self.root / NAME
        (self.profile / "src").mkdir(parents=True)
        self.version = self.profile / "src/_version.py"
        self.version.write_text('__version__ = "fixture-edition"\n')
        self.spec = dict(image=os.getenv("ENVCERT_TEST_PYTEST_IMAGE", "offline-pytest"),
                         files=["src/_version.py"], fixtures=["tests/data/amounts.json"])
        self.manifest = self.profile / "project.json"
        self.manifest.write_text(json.dumps(self.spec))

    def test_profile_is_scoped_and_only_metadata_is_exposed(self):
        self.assertIsNone(history.project_info(None, NAME))
        self.assertIsNone(history.project_info(self.root, "offline/other"))
        info = history.project_info(self.root, NAME.upper())
        self.assertEqual(set(info), {"image", "files", "sha256"})
        self.assertEqual(info["files"], ["src/_version.py", "tests/data/amounts.json"])
        self.assertNotIn("fixture-edition", repr(project.load(self.root, NAME)))
        self.assertNotIn(str(self.root), repr(info))
        self.version.write_text('__version__ = "different"\n')
        self.assertNotEqual(info["sha256"], history.project_info(self.root, NAME)["sha256"])
        self.manifest.unlink()
        with self.assertRaisesRegex(ValueError, "Cannot read"):
            project.load(self.root, NAME)

    def test_rejects_bad_paths_links_large_files_secrets_and_unsupported_inputs(self):
        for changes in [dict(image="--extra"), dict(command="build"), dict(files=["/abs.py"]),
                        dict(files=["../secret.py"]), dict(files=["src/../x.py"]), dict(files=["src/.env"]),
                        dict(files=["test_checkout.py"]), dict(files=["src/_version.py", "src/_VERSION.py"]),
                        dict(fixtures=["tests/conftest.py"]), dict(fixtures=["config.json"]),
                        dict(fixtures=[f"tests/{i}.txt" for i in range(32)])]:
            self.manifest.write_text(json.dumps(dict(self.spec, **changes)))
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                project.load(self.root, NAME)
        self.manifest.write_text(json.dumps(self.spec))
        for text in ("x" * 512_001, "ghp_" + "0" * 20, "contains\0binary"):
            self.version.write_text(text)
            with self.assertRaises(ValueError):
                project.load(self.root, NAME)
        external = self.root / "other.py"
        external.write_text("unrelated")
        self.version.unlink()
        self.version.symlink_to(external)
        with self.assertRaises(ValueError) as error:
            project.load(self.root, NAME)
        self.assertNotIn(str(self.root), str(error.exception))
        self.version.unlink()
        self.version.parent.rmdir()
        self.version.parent.symlink_to(self.root)
        with self.assertRaises(ValueError):
            project.load(self.root, NAME)

    def test_rejects_tracked_file_or_ancestor_collision_and_missing_fixture(self):
        loaded = project.load(self.root, NAME)
        with self.assertRaisesRegex(ValueError, "relative"):
            source.stage({"../outside.txt": "blocked"}, self.profile)
        for path in ["SRC/_version.py", "src", "src/_version.py/data"]:
            with patch("subprocess.check_output", return_value=f"100644 blob abc 1\t{path}\0".encode()), \
                    self.assertRaisesRegex(ValueError, "conflicts"):
                source.snapshot(self.root, "a"*40, loaded.files)
        with patch("subprocess.check_output", return_value=b""), self.assertRaisesRegex(ValueError, "absent"):
            source.snapshot(self.root, "a"*40, loaded.files)
        with patch("subprocess.check_output", return_value=b"120000 blob abc 8\ttests/data/amounts.json\0"), \
                self.assertRaisesRegex(ValueError, "symlink"):
            source.snapshot(self.root, "a"*40, loaded.files)

    def test_unsupported_changes_are_incomplete(self):
        pr = dict(number=1, title="Docs", labels=["envcert"], head="b"*40, base="a"*40)
        with patch.object(source, "snapshot", return_value={}):
            report, _ = engine.review(pr, self.root)
        self.assertEqual(report["status"], "incomplete")

    def fixture(self):
        folder = self.root / "git"
        folder.mkdir()

        def git(*args):
            env = dict(PATH=os.environ["PATH"], HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
            return subprocess.check_output(["git", "-c", "user.name=Offline", "-c", "user.email=qa@example.invalid",
                                            *args], cwd=folder, env=env).decode().strip()

        git("init", "-q", "--template=")
        (folder / "src").mkdir()
        (folder / "tests/data").mkdir(parents=True)
        (folder / "tests/cart").mkdir()
        fixture = folder / "tests/data/amounts.json"
        code = folder / "src/cart.py"
        code.write_text("from _version import __version__\ndef free(x): return x > 50\n")
        fixture.write_text("[1, 2]")
        git("add", "src", "tests")
        git("commit", "-qm", "Before")
        base = git("rev-parse", "HEAD")
        code.write_text(code.read_text().replace("x > 50", "x >= 50"))
        fixture.write_text("[20, 70]")
        (folder / "tests/cart/test_orders.py").write_text(
            "import json, pytest\nfrom pathlib import Path\nfrom cart import free\n"
            "@pytest.fixture\ndef amounts(): return json.loads(Path('tests/data/amounts.json').read_text())\n"
            "def test_small_and_large(amounts):\n    assert not free(amounts[0])\n    assert free(amounts[1])\n")
        git("add", "src", "tests")
        git("commit", "-qm", "After")
        return folder, base, git("rev-parse", "HEAD")

    def test_same_inputs_in_measurement_replay_preview_and_stale_approval(self):
        folder, base, head = self.fixture()
        store = Store(self.root / "db")
        pr = dict(number=42, title="Include 50", state="merged", head=head, labels=[], issues=[],
                  updated_at="2026-04-01T00:00:00Z", additions=15, deletions=2)
        with patch.object(github, "history", return_value=dict(name=NAME, identity="R_2", prs=[pr])), \
                patch.object(github, "artifacts", return_value=([], [])):
            store.connect(NAME)
        info = history.project_info(self.root, NAME)
        config = local_omp.configuration("offline", 8792)
        runner = history.History(store, "unused-image", config, projects=self.root)
        request = dict(name=NAME, head=head, omp=config)
        with self.assertRaisesRegex(ValueError, "Project inputs changed"):
            runner.start(1, 42, request)
        request["project"] = info["sha256"]
        self.assertTrue(runner.status()["projects"])
        remote = Remote()
        remote.tip = head
        snapshot, execute = source.snapshot, sandbox.run
        real = bool(os.getenv("ENVCERT_TEST_PYTEST_IMAGE"))
        pinned = history._image(self.spec["image"]) if real else "sha256:" + "b"*64
        observed = []

        def run(tree, payload, image):
            observed.append((tree["src/_version.py"], tree["tests/data/amounts.json"], image))
            if real:
                return execute(tree, payload, image)
            if "probe" in payload:
                return {}
            module = payload["tests"][0][:-3].replace("/", ".")
            case = "test_small_and_large" if module.endswith("test_orders") else "test_free_regression_1"
            return {module + "." + case: ["pass", ""]}

        def propose(context, config, *, inventory):
            return local_omp.assertions("assert free(50) is True", context["targets"], inventory), "fixture"

        with patch.object(history, "_revisions", return_value=({"title":"Orders", "additions":10, "deletions":2,
                "base":{"sha":base}, "merged_at":"2026-04-01"}, base, head)), patch.object(history, "_fetch"), \
                patch.object(history, "_image", return_value=pinned) as image, \
                patch.object(source, "snapshot", side_effect=lambda _, *a, **kw: snapshot(folder, *a, **kw)), \
                patch.object(local_omp, "generate", side_effect=propose) as model, \
                patch.object(sandbox, "run", side_effect=run), patch.object(github, "_gh", side_effect=remote.gh):
            runner.start(1, 42, request)
            deadline = time.monotonic() + (180 if real else 5)
            while (job := runner.status()["jobs"][0])["active"] and time.monotonic() < deadline:
                time.sleep(.02)
            self.assertTrue(job.get("generated"), job)
            original, replay = store.run(1), store.run(job["run"])
            self.assertEqual(image.call_args_list[0].args, (self.spec["image"],))
            self.assertEqual(original["historical"]["project"], info)
            self.assertEqual(original["tests"][0]["base"], "pass")
            self.assertEqual(replay["historical"], original["historical"])
            if real:
                self.assertGreater(replay["agent"]["caught"], 0)
            self.assertNotIn("fixture-edition", repr(model.call_args))
            self.assertNotIn("[20, 70]", repr(model.call_args))
            data = dict(name=NAME, selected=[0])
            plan = test_pr.Proposal(store, 1, 42, job["run"], data, projects=self.root).preview(b"secret")
            self.assertEqual(plan["project"], info)
            self.assertTrue(plan["token"], plan)
            self.assertGreater(len(observed), 4)
            self.assertEqual(set(observed), {(self.version.read_text(), "[20, 70]", pinned)})
            self.version.write_text("__version__ = 'new'\n")
            request["project"] = history.project_info(self.root, NAME)["sha256"]
            with self.assertRaisesRegex(ValueError, "Project inputs changed"):
                runner.start(1, 42, dict(request, measurement=1))
            with self.assertRaisesRegex(ValueError, "Project inputs changed"):
                test_pr.Proposal(store, 1, 42, job["run"], data, projects=self.root)
            self.assertFalse(remote.writes)
