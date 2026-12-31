"""Explicit historical PR measurements, isolated from selection and Actions."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import tempfile
from threading import Event, Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from envcert.dashboard import github, history
from envcert.dashboard.evidence import presentation
from envcert.dashboard.server import Server
from dashboard_client import pair
from envcert.dashboard.store import Store
from envcert.review import sandbox

NAME = "owner/repo"
HEAD, TIP, BASE = "a"*40, "b"*40, "c"*40
IMAGE = "sha256:" + "d"*64
CONFIRM = dict(name=NAME, head=HEAD)


def repo(name):
    pr = dict(number=12, head=HEAD, title="A change", state="merged", labels=[], issues=[],
              updated_at="2026-03-01T00:00:00Z", additions=1, deletions=2)
    return dict(name=name, identity="id-" + name, prs=[pr, dict(pr, number=13, state="open")])


def remote():
    return dict(number=12, head=dict(sha=HEAD), title="A change", state="closed", merged_at="2026-02-27",
                additions=1, deletions=2, base=dict(sha=TIP, repo=dict(full_name=NAME, node_id="id-"+NAME)))


class TestHistoricalReview(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name) / "dashboard.db")
        with patch.object(github, "history", side_effect=repo), patch.object(github, "artifacts", return_value=([], [])):
            self.rid, _ = self.store.connect(NAME)
            self.other, _ = self.store.connect("owner/other")
        self.runner = history.History(self.store, "local-image")

    def wait(self):
        for _ in range(200):
            job, = self.runner.status()["jobs"]
            if not job["active"]:
                return job
            time.sleep(.01)
        self.fail("worker still running")

    @patch.object(history, "_image", return_value=IMAGE)
    @patch.object(history, "_fetch")
    @patch.object(github, "_gh")
    def test_replay_selection_independent_pinned_and_persistent(self, api, fetch, image):
        api.side_effect = [remote(), dict(merge_base_commit=dict(sha=BASE))]
        base = {"core.py": "def ok(x): return x > 5\n"}
        head = {"core.py": "def ok(x): return x >= 5\n", "test_a.py": "def test_ok(): assert ok(5)\n"}
        seen = []

        def run(tree, request, image):
            self.assertEqual(image, IMAGE)
            if "probe" in request:
                return {}
            seen.append(tree["test_a.py"])
            return {"test_a.test_ok[5]": ["fail" if "x > 5" in tree["core.py"] else "pass", ""]}

        with patch.object(history.engine.source, "snapshot", side_effect=[base, head]) as snapshots, \
                patch.object(sandbox, "run", side_effect=run):
            self.runner.start(self.rid, 12, CONFIRM)
            job = self.wait()
        self.assertIn("run", job)
        self.assertEqual([c.args[1] for c in snapshots.call_args_list], [BASE, HEAD])
        self.assertEqual(fetch.call_args.args[1:], (NAME, BASE, HEAD))
        self.assertTrue(all(c.kwargs == {"method":"GET"} for c in api.call_args_list))
        self.assertEqual(api.call_args.args[0], f"repos/{NAME}/compare/{TIP}...{HEAD}?per_page=1")
        self.assertEqual(set(seen), {head["test_a.py"]})
        self.assertGreater(len(seen), 2)
        restored = Store(self.store.path)
        doc = restored.run(job["run"])
        self.assertEqual((doc["base"], doc["head"], doc["historical"]["image"]), (BASE, HEAD, IMAGE))
        self.assertEqual(doc["tests"][0]["change"], "added")
        self.assertEqual(doc["reasons"], ["Manual historical review · merged PR"])
        self.assertEqual(doc["agent"]["status"], "disabled")
        first, other = restored.state()["repos"]
        self.assertFalse(first["enabled"])
        self.assertEqual(first["prs"][0]["runs"][0]["source"], "Local replay")
        self.assertFalse(other["prs"][0]["runs"])

    def test_http_confirmation_deduplication_and_error_recovery(self):
        gate = Event()

        def unavailable(*args):
            gate.wait(3)
            raise ValueError("Start Docker")

        with Server(0, self.store) as server, patch.object(history, "measure", side_effect=unavailable) as mock:
            self.runner = server.history
            Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)

            auth = pair(server)

            def post(data, origin=server.url):
                url = server.url + "/api/repos/1/prs/12/review"
                return json.load(urlopen(Request(url, json.dumps(data).encode(), headers={
                    **auth, "Origin": origin, "Content-Type": "application/json", "X-EnvCert": "dashboard"}), timeout=3))

            for payload, origin, status in [(CONFIRM, "", 403), (CONFIRM, "https://example.org", 403),
                                            (dict(CONFIRM, head=TIP), server.url, 400),
                                            (dict(CONFIRM, image="caller-image"), server.url, 400)]:
                with self.assertRaises(HTTPError) as exc:
                    post(payload, origin)
                self.assertEqual(exc.exception.code, status)
            self.assertFalse(mock.called)
            self.assertTrue(post(CONFIRM)["active"])
            self.assertTrue(post(CONFIRM)["active"])
            self.assertEqual(len(json.load(urlopen(Request(server.url + "/api/history", headers=auth)))["jobs"]), 1)
            gate.set()
            self.assertEqual(self.wait()["error"], "Start Docker")
            mock.assert_called_once()
            self.assertTrue(post(CONFIRM)["active"])
            self.assertEqual(self.wait()["error"], "Start Docker")
            self.assertEqual(mock.call_count, 2)
            self.assertFalse(self.store.state()["repos"][0]["prs"][0]["runs"])
            server.shutdown()

    @patch.object(history, "_image", return_value=IMAGE)
    @patch.object(history, "_fetch")
    @patch.object(github, "_gh")
    def test_scope_and_stale_data(self, api, fetch, image):
        local, _ = self.store.connect("local/repo", local=True)
        for rid, number in ((local, 12), (self.rid, 13), (self.other, 12)):
            with self.assertRaises(ValueError):
                self.runner.start(rid, number, CONFIRM)
        for row in (dict(remote(), state="open"), dict(remote(), head=dict(sha=TIP)),
                    dict(remote(), number=15), dict(remote(), merged_at=None),
                    dict(remote(), base=dict(sha=TIP, repo=dict(node_id="wrong", full_name=NAME)))):
            api.return_value = row
            self.runner.start(self.rid, 12, CONFIRM)
            self.assertIn("Sync GitHub", self.wait()["error"])
        fetch.assert_not_called()

    def test_collection_errors_are_evidence_not_test_counts(self):
        row = dict(name="test_x.py", base="error", head="missing", detail="Base: missing module")
        case = dict(name="test_x.test_ok", base="missing", head="pass")
        doc = dict(historical={"base_tip": TIP}, tests=[row, case], gaps=[])
        view = presentation(doc)
        self.assertEqual(view["tests"], [case])
        self.assertEqual(view["diagnostics"], [row])
        self.assertIn("Base: missing module", view["gaps"][0])
        self.assertEqual(doc["tests"], [row, case])
        self.assertFalse(doc["gaps"])

    def test_git_and_image_fail_closed(self):
        with patch("subprocess.run", side_effect=subprocess.CalledProcessError(1, "private")) as proc:
            with self.assertRaisesRegex(ValueError, "original commits") as exc:
                history._fetch(Path("/tmp"), NAME, BASE, HEAD)
            self.assertNotIn("private", str(exc.exception))
            self.assertEqual(proc.call_args.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "https")
            with self.assertRaisesRegex(ValueError, "Start Docker"):
                history._image("missing")
            with self.assertRaisesRegex(ValueError, "Invalid"):
                history._image("--help")
