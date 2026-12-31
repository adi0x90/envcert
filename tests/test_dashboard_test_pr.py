"""A selected test PR requires an exact, current preview and a separate confirmation."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from envcert.dashboard import bundle, github, history, local_omp, test_pr
from envcert.dashboard.server import Server
from dashboard_client import pair
from envcert.dashboard.store import Store
from envcert.review import sandbox

NAME = "offline/shop"
TIP = "a" * 40
IMAGE = "sha256:" + "b" * 64
BRANCH = "envcert/tests-pr-42"
PATH = "tests/cart/test_envcert_pr_42.py"


def seed(store, image=IMAGE):
    pr = dict(number=42, title="Shipping threshold", state="merged", head=TIP, labels=[],
              issues=[], updated_at="2026-04-01T00:00:00Z", additions=15, deletions=2)
    with patch.object(github, "history", return_value=dict(name=NAME, identity="R_2", prs=[pr])), \
            patch.object(github, "artifacts", return_value=([], [])):
        store.connect(NAME)
    target = "src/cart.py:free"
    tests = local_omp.assertions("assert free(50) is True\nassert free(49) is False\nassert free(0) is True",
                                 {target: dict(module="cart")})
    variants = [dict(id=str(i), target=target, status="survived", description="Boundary") for i in range(2)]
    doc = dict(schema=1, repository=NAME, head=TIP, base="d"*40, number=42, title=pr["title"], historical=dict(image=image),
               stage="measure", status="reviewed", gaps=[], issues=[], tests=[], variants=variants, suggestions=[],
               targets=[target], test_files=["tests/cart/test_shipping.py"], agent={"status":"disabled"})
    original = store.save_history(1, doc)
    for i, test in enumerate(tests):
        test.update(head="pass" if i < 2 else "fail", base="missing", status="confirmed" if i < 2 else "failed",
                    detail="", kills=[str(i)] if i < 2 else [])
    run = store.save_history(1, dict(doc, stage="replay", suggestions=tests, agent=dict(
        measurement=original, caught=2, status="completed", protocol="independent-assertions")))
    return run


class Remote:
    def __init__(self):
        self.meta = dict(full_name=NAME, id=2, node_id="R_2", private=True, visibility="private",
                         default_branch="trunk", permissions=dict(push=True))
        self.tip = "f"*40
        self.head = self.pr = self.file = None
        self.tree, self.writes = [], []
        self.reject_pr = False
        self.mode = "100644"
        self.after_create = lambda: None

    def gh(self, endpoint, method, payload=None):
        assert endpoint.startswith("repos/" + NAME)
        path = endpoint[len("repos/" + NAME):].split("?")[0]
        if method == "GET":
            if path == "":
                return self.meta
            if path == "/git/ref/heads/trunk":
                return dict(ref="refs/heads/trunk", object=dict(sha=self.tip))
            if path == "/git/matching-refs/heads/" + BRANCH:
                return [dict(ref="refs/heads/" + BRANCH, object=dict(sha=self.head))] if self.head else []
            if path == "/git/trees/" + self.tip:
                return dict(tree=self.tree, truncated=False)
            if path == "/git/trees/" + "c"*40:
                return dict(tree=[dict(path=PATH, mode=self.mode, type="blob",
                                       sha=bundle.blob_id(self.file))], truncated=False)
            if path == "/git/commits/" + self.tip:
                return dict(tree=dict(sha="old-tree"))
            if path == "/commits/" + "c"*40:
                return dict(sha="c"*40, parents=[dict(sha=self.tip)], files=[dict(
                    filename=PATH, status="added", sha=bundle.blob_id(self.file))])
            if path == "/pulls":
                return [self.pr] if self.pr else []
            if path == "/pulls/53":
                return self.pr
        if method == "POST":
            self.writes.append(path)
            if path == "/git/trees":
                assert payload["base_tree"] == "old-tree"
                item, = payload["tree"]
                assert item["path"] == PATH and item["mode"] == "100644" and item["type"] == "blob"
                self.file = item["content"]
                return dict(sha="new-tree")
            if path == "/git/commits":
                assert payload["parents"] == [self.tip] and payload["tree"] == "new-tree"
                return dict(sha="c"*40)
            if path == "/git/refs":
                assert not self.head and payload["ref"] == "refs/heads/" + BRANCH
                self.head = payload["sha"]
                return {}
            if path == "/pulls":
                if self.reject_pr:
                    raise github.GitHubError("PR denied")
                assert not self.pr and payload["base"] == "trunk" and payload["head"] == BRANCH
                self.pr = dict(number=53, state="open", base=dict(ref="trunk", repo=self.meta, sha=self.tip),
                               head=dict(ref=BRANCH, repo=self.meta, sha=self.head))
                self.after_create()
                return self.pr
        raise AssertionError((method, path))


class TestProposal(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(Path(tmp.name)/"state.db")
        self.run_id = seed(self.store)
        self.data = dict(name=NAME, selected=[1])
        self.remote = Remote()
        self.results = {"tests.cart.test_envcert_pr_42.test_free_regression_2": ["pass", ""]}
        for mock in [patch.object(github, "_gh", side_effect=self.remote.gh), patch.object(history, "_fetch"),
                     patch.object(history, "_image", return_value=IMAGE),
                     patch.object(history.engine.source, "snapshot", return_value={}),
                     patch.object(sandbox, "run", side_effect=lambda *_: self.results)]:
            mock.start()
            self.addCleanup(mock.stop)

    def proposal(self, data=None):
        return test_pr.Proposal(self.store, 1, 42, self.run_id, data or self.data)

    def confirm(self):
        plan = self.proposal().preview(b"secret")
        self.assertIn("free(49)", plan["diff"])
        self.assertNotIn("free(50)", plan["diff"])
        self.assertNotIn("free(0)", plan["diff"])
        self.assertTrue(plan["token"])
        return dict(self.data, confirm=NAME, expires=plan["expires"], token=plan["token"])

    def test_partial_recovery_and_duplicate_confirmation(self):
        doc = self.store.run(self.run_id)
        data = self.confirm()
        self.assertFalse(self.remote.writes)
        self.remote.reject_pr = True
        with self.assertRaisesRegex(ValueError, "denied"):
            self.proposal().create(b"secret", data)
        self.remote.reject_pr = False
        self.assertTrue(self.proposal().preview(b"secret")["reuse"])
        for _ in range(2):
            self.assertEqual(self.proposal().create(b"secret", data)["number"], 53)
        self.assertEqual(self.remote.writes, ["/git/trees", "/git/commits", "/git/refs", "/pulls", "/pulls"])
        self.assertEqual(self.proposal().preview(b"secret")["existing"], 53)
        self.assertEqual(self.store.run(self.run_id), doc)
        meta = Store(self.store.path).state()["repos"][0]["prs"][0]["runs"]
        self.assertEqual(next(r for r in meta if r["id"] == self.run_id)["test_pr"], {"number":53,"selected":[1]})

    def test_readback_requires_current_private_target_and_exact_base(self):
        data = self.confirm()
        self.remote.after_create = lambda: self.remote.pr["base"].update(sha="e"*40)
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.proposal().create(b"secret", data)
        self.remote.pr["base"]["sha"] = self.remote.tip
        self.remote.pr = None
        self.remote.after_create = lambda: self.remote.meta.update(visibility="internal")
        with self.assertRaisesRegex(ValueError, "unconfirmed"):
            self.proposal().create(b"secret", data)
        self.assertFalse(any(r.get("test_pr") for r in self.store.state()["repos"][0]["prs"][0]["runs"]))

    def test_reused_branch_must_have_regular_file_mode(self):
        data = self.confirm()
        self.remote.reject_pr = True
        with self.assertRaisesRegex(ValueError, "denied"):
            self.proposal().create(b"secret", data)
        self.remote.mode = "100755"
        with self.assertRaisesRegex(ValueError, "regular test file"):
            self.proposal().preview(b"secret")

    def test_refuses_stale_changed_unapproved_and_public(self):
        data = self.confirm()
        for changed in (dict(data, selected=[0]), dict(data, token=""), dict(data, confirm="other/repo"),
                        dict(data, expires=1)):
            with self.assertRaises(ValueError):
                self.proposal(changed).create(b"secret", changed)
        self.remote.tip = "a"*40
        with self.assertRaises(ValueError):
            self.proposal().create(b"secret", data)
        self.remote.tip = "f"*40
        for changes in (dict(visibility="public"), dict(private=False), dict(node_id="other"),
                        dict(archived=True), dict(permissions={"push":False})):
            with patch.dict(self.remote.meta, changes), self.assertRaises(ValueError):
                self.proposal().create(b"secret", data)
        self.assertFalse(self.remote.writes)

    def test_no_approval_for_incomplete_checks_or_conflicts(self):
        key = next(iter(self.results))
        for status in ("skip","error","fail"):
            self.results[key] = [status, "example"]
            self.assertFalse(self.proposal().preview(b"secret")["token"])
        self.results = {"other": ["pass",""]}
        self.assertFalse(self.proposal().preview(b"secret")["token"])
        for path in (PATH, "tests/cart", "Tests"):
            self.remote.tree = [dict(type="blob", path=path)]
            with self.assertRaisesRegex(ValueError, "conflicts"):
                self.proposal().preview(b"secret")
        self.remote.head, self.remote.file = "c"*40, "someone else's work"
        with self.assertRaisesRegex(ValueError, "other changes"):
            self.proposal().preview(b"secret")
        self.assertFalse(self.remote.writes)

    def test_scoped_server_sources_and_selection(self):
        for invalid in (None, [], [True], [0,0], [-1], [3], [2], "0"):
            with self.assertRaises(ValueError):
                self.proposal(dict(self.data, selected=invalid))
        doc = self.store.run(self.run_id)
        self.store.ingest(1, dict(doc, title="Untrusted import"))
        for rid, number, run in ((1,42,1),(1,42,3),(1,41,2),(2,42,2)):
            with self.assertRaises(ValueError):
                test_pr.Proposal(self.store, rid, number, run, self.data)
        doc["suggestions"][1]["code"] += "\nprint('never')"
        with self.assertRaisesRegex(ValueError, "reproduce"):
            test_pr._module(doc, [1])
        self.assertFalse(self.remote.writes)

    def test_http_origin_and_payload(self):
        with Server(0, self.store) as server:
            Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.shutdown)

            auth = pair(server)

            def post(op, data, origin=server.url):
                url = server.url + "/api/repos/1/prs/42/runs/2/tests/" + op
                req = Request(url, json.dumps(data).encode(), headers={**auth, "Origin":origin,
                              "Content-Type":"application/json", "X-EnvCert":"dashboard"})
                return json.load(urlopen(req,timeout=4))

            plan = post("preview", self.data)
            data = dict(self.data, confirm=NAME, token=plan["token"], expires=plan["expires"])
            for invalid, origin in ((data, ""), (dict(data, code="xyz"), server.url), (dict(data, path="y"), server.url)):
                with self.assertRaises(HTTPError):
                    post("create", invalid, origin)
            self.assertFalse(self.remote.writes)
            self.assertEqual(post("create", data)["number"],53)
            server.shutdown()
