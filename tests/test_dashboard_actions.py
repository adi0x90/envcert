"""Exercise the real dashboard and installation against an offline GitHub double."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from envcert.dashboard import actions, bundle, github
from envcert.dashboard.server import Server
from dashboard_client import pair
from envcert.dashboard.store import Store


class Target:
    """A fresh repository, checks and variable API. No transport to a remote."""

    name = "offline/example"

    def __init__(self):
        self.meta = dict(
            node_id="R_2",
            id=2,
            full_name=self.name,
            private=True,
            visibility="private",
            archived=False,
            default_branch="trunk",
            owner={"type": "User"},
            permissions={"push": True},
            allow_squash_merge=True,
        )
        self.base = "a" * 40
        self.head = None
        self.pr = None
        self.saved = {"ENVCERT_OMP": "true", "UNRELATED": "not for browser"}
        self.custom = {
            "README.md": "Existing project",
            ".github/workflows/check.yml": "existing workflow",
            "src/envcert/__init__.py": "raise RuntimeError('target package imported')",
        }
        self.main = dict(self.custom)
        self.proposed = {}
        self.writes = []
        self.fail = ""
        self.policy = True
        self.protected = True
        self.scopes = b"X-Oauth-Scopes: repo, workflow\r\n"
        self.extra = False

    def history(self, name):
        return dict(name=name, identity="R_2" if name == self.name else "R_3", prs=[], cursor=None)

    def gh(self, endpoint, *fields, method="GET", payload=None, binary=False):
        if endpoint == "user":
            assert binary and fields == ("--include", "--jq", "empty") and method == "GET"
            return self.scopes
        assert endpoint.startswith("repos/" + self.name)
        path = endpoint[len("repos/" + self.name) :].split("?")[0]
        if method != "GET":
            self.writes.append((method, path, payload))
        if self.fail and self.fail in (path, (payload or {}).get("name")):
            raise github.GitHubError("GitHub refused the operation.")
        if method == "GET":
            if path == "":
                return self.meta
            if path == "/actions/permissions":
                return dict(enabled=self.policy)
            if path == "/environments/envcert-omp":
                return dict(
                    protection_rules=[dict(type="required_reviewers", reviewers=[dict(id=7)])],
                    deployment_branch_policy=dict(custom_branch_policies=self.protected),
                )
            if path == "/environments/envcert-omp/deployment-branch-policies":
                return dict(total_count=1, branch_policies=[dict(type="branch", name="trunk")])
            if path == "/environments/envcert-omp/secrets/ENVCERT_OPENAI_API_KEY":
                return dict(name="ENVCERT_OPENAI_API_KEY")
            if path == "/actions/variables":
                return dict(
                    total_count=len(self.saved), variables=[dict(name=k, value=v) for k, v in self.saved.items()]
                )
            if path == "/actions/organization-variables":
                return dict(total_count=1, variables=[dict(name="ENVCERT_REVIEW", value="true")])
            if path == "/actions/workflows/envcert-pr-review.yml":
                return dict(path=bundle.WORKFLOW, state="active")
            if path == "/commits":
                assert "sha=trunk" in endpoint
                return [dict(sha=self.base, commit=dict(tree=dict(sha="t" * 40)))]
            if path.startswith("/git/trees/"):
                source = self.main if path.endswith("t" * 40) else self.proposed
                return dict(
                    truncated=False,
                    tree=[
                        dict(path=k, type="blob", mode="100644", sha=bundle.blob_id(v)) for k, v in source.items()
                    ],
                )
            if path.startswith("/git/matching-refs/"):
                return [dict(ref="refs/heads/" + bundle.BRANCH, object=dict(sha=self.head))] if self.head else []
            if path.startswith("/compare/"):
                rows = [dict(filename=p, status="added") for p in self.proposed if p not in self.main]
                return dict(total_commits=2 if self.extra else 1, commits=[dict(sha=self.head)], files=rows)
            if path == "/pulls":
                return [self.pr] if self.pr else []
            if path == "/pulls/7":
                return self.pr
        elif method == "POST" and path == "/git/trees":
            assert payload["base_tree"] == "t" * 40
            self.proposed = dict(self.main)
            for row in payload["tree"]:
                assert row["path"] not in self.main and row["mode"] == "100644" and row["type"] == "blob"
                self.proposed[row["path"]] = row["content"]
            return dict(sha="new-tree")
        elif method == "POST" and path == "/git/commits":
            assert payload["tree"] == "new-tree" and payload["parents"] == [self.base]
            return dict(sha="b" * 40)
        elif method == "POST" and path == "/git/refs":
            assert payload["ref"] == "refs/heads/" + bundle.BRANCH and not self.head
            self.head = payload["sha"]
            return {}
        elif method == "POST" and path == "/pulls":
            assert payload["head"] == bundle.BRANCH and payload["base"] == "trunk"
            self.pr = dict(
                number=7,
                state="open",
                mergeable=True,
                mergeable_state="clean",
                head=dict(ref=bundle.BRANCH, sha=self.head, repo=self.meta),
                base=dict(ref="trunk", repo=self.meta),
            )
            return self.pr
        elif method == "PUT" and path == "/pulls/7/merge":
            assert payload == dict(sha=self.head, merge_method="squash")
            self.main = self.proposed.copy()
            self.base = "c" * 40
            self.pr.update(state="closed", merged_at="2026-12-31T07:00:00Z")
            return dict(merged=True)
        elif path.startswith("/actions/variables"):
            key = payload["name"]
            assert key in (*actions.KEYS, actions.APPROVAL)
            assert (method, path) == (
                ("PATCH", "/actions/variables/" + key) if key in self.saved else ("POST", "/actions/variables")
            )
            self.saved[key] = payload["value"]
            return {}
        raise AssertionError((method, endpoint))


class TestSetup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = Store(self.root / "db")
        self.remote = Target()
        for mock in [
            patch.object(github, "history", self.remote.history),
            patch.object(github, "_gh", self.remote.gh),
            patch.object(github, "artifacts", return_value=([], [])),
        ]:
            mock.start()
            self.addCleanup(mock.stop)
        self.server = Server(0, self.store)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.auth = pair(self.server)
        self.fetch("connect", dict(name=self.remote.name))
        self.path = "repos/1/actions"

    def fetch(self, path, data=None, origin=True):
        headers = {**self.auth, "X-EnvCert": "dashboard", "Content-Type": "application/json"}
        if origin:
            headers["Origin"] = self.server.url
        req = Request(
            self.server.url + "/api/" + path, None if data is None else json.dumps(data).encode(), headers
        )
        with urlopen(req, timeout=6) as response:
            return json.load(response)

    def act(self, op, status=None):
        state = status or self.fetch(self.path)
        return self.fetch(self.path + "/" + op, dict(token=state["token"], name=self.remote.name))

    def save(self, enabled=True, labels=("review-me", "bug"), lines=25):
        self.fetch("repos/1/settings", dict(enabled=enabled, labels=labels, min_lines=lines))

    def test_related_files_only_then_merge_and_verify_variables(self):
        self.save()
        status = self.fetch(self.path)
        self.assertEqual(status["state"], "missing")
        self.assertTrue(status["install"])
        self.assertNotIn("not for browser", json.dumps(status))
        self.assertFalse(self.remote.writes)
        pending = self.act("install")
        self.assertTrue(pending["merge"])
        self.assertFalse(pending["install"])
        self.assertEqual(pending["pr"]["number"], 7)
        self.assertEqual(self.remote.main, self.remote.custom)
        with self.assertRaises(HTTPError):
            self.act("install", status)
        result = self.act("merge")
        self.assertEqual(result["state"], "installed")
        self.assertEqual(result["pr"]["state"], "merged")
        self.assertTrue(result["apply"])
        self.assertEqual(self.remote.main, {**self.remote.custom, **bundle.files()})
        self.check_target()
        applied = self.act("apply")
        self.assertEqual(applied["variables"], applied["draft"])
        self.assertFalse(applied["apply"])
        self.assertFalse(applied["changes"])
        before = len(self.remote.writes)
        with self.assertRaises(HTTPError):
            self.act("apply")
        self.assertEqual(len(self.remote.writes), before)
        self.save(lines=40)
        self.act("apply")
        self.assertEqual([w[2]["value"] for w in self.remote.writes[before:]], ["false", "40", "true"])
        self.save(False, lines=40)
        self.act("apply")
        self.assertEqual(self.remote.saved["ENVCERT_REVIEW"], "false")
        self.assertEqual(self.remote.saved["ENVCERT_OMP"], "true")
        self.assertEqual(self.remote.saved["UNRELATED"], "not for browser")

    def test_workflow_scope_checked_before_creating_setup_tree(self):
        status = self.fetch(self.path)
        self.remote.scopes = b"HTTP/2 200\r\nX-Oauth-Scopes: gist, read:org, repo\r\n"
        blocked = self.fetch(self.path)
        self.assertFalse(blocked["install"])
        self.assertIn("gh auth refresh", " ".join(blocked["warnings"]))
        with self.assertRaises(HTTPError):
            self.act("install", status)
        self.assertFalse(self.remote.writes)
        self.remote.scopes = b"HTTP/2 200\r\n"
        self.assertTrue(self.fetch(self.path)["install"])

    def check_target(self):
        for name, text in self.remote.main.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        caller = self.remote.main[bundle.WORKFLOW]
        called = self.remote.main[bundle.REUSABLE]
        self.assertIn("uses: ./" + bundle.REUSABLE, caller)
        self.assertIn("uses: ./" + bundle.ROOT + "/action", called)
        self.assertEqual(
            called.count(
                "vars.ENVCERT_OMP_APPROVAL == format('v1/{0}/{1}', github.repository_id, vars.ENVCERT_MODEL)"
            ),
            2,
        )
        self.assertIn("environment: envcert-omp", called)
        self.assertNotIn("vars.ENVCERT_OMP ==", called)
        self.assertEqual(called.count("secrets.ENVCERT_OPENAI_API_KEY"), 1)
        for source in (caller, called, self.remote.main[bundle.ROOT + "/action/action.yml"]):
            self.assertNotIn("/src", source)
            self.assertIn("github.workspace }}/" + bundle.ROOT, source)
        env = dict(PATH=os.environ["PATH"], PYTHONPATH=str(self.root / bundle.ROOT))
        cmd = [sys.executable, "-P", "-S"]
        subprocess.run(
            cmd + ["-c", "import envcert.review.engine, envcert.review.github, envcert.review.omp"],
            check=True,
            cwd=self.root,
            env=env,
        )
        meta = dict(number=5, title="Unselected", base="a" * 40, head="b" * 40, labels=[], issues=[])
        (self.root / "metadata").write_text(json.dumps(meta))
        subprocess.run(
            cmd + ["-m", "envcert", "review", "--metadata", "metadata"], check=True, cwd=self.root, env=env
        )
        self.assertEqual(json.loads((self.root / "review-output/review.json").read_text())["status"], "skipped")

    def test_known_previous_runner_allows_rules_but_no_new_omp_approval(self):
        files = bundle.files()
        self.remote.main.update(files)
        self.remote.saved["ENVCERT_MODEL"] = "openai/example"
        old = {path: bundle.blob_id("previous " + path) for path in bundle.PREVIOUS_BLOBS}
        self.remote.main.update({path: "previous " + path for path in old})
        with patch.object(bundle, "PREVIOUS_BLOBS", old):
            status = self.fetch(self.path)
            self.assertEqual(status["state"], "installed")
            self.assertIn("Earlier", status["detail"])
            self.assertTrue(status["apply"])
            self.assertFalse(status["omp-on"])
            self.remote.main[next(iter(old))] = "custom"
            self.assertEqual(self.fetch(self.path)["state"], "conflict")
        self.assertFalse(self.remote.writes)

    def test_partial_setup_reuses_branch_and_checks_block_merge(self):
        self.remote.fail = "/pulls/7/merge"
        self.act("install")
        self.assertIn("error", self.act("merge"))
        self.remote.pr.update(mergeable_state="blocked")
        self.assertFalse(self.fetch(self.path)["merge"])
        self.remote.pr = None
        self.remote.fail = ""
        records = len(self.remote.writes)
        self.assertEqual(self.act("install")["state"], "pending")
        self.assertEqual([w[1] for w in self.remote.writes[records:]], ["/pulls"])
        self.remote.proposed["another-file"] = "unrelated"
        self.assertEqual(self.fetch(self.path)["state"], "conflict")
        with self.assertRaises(HTTPError):
            self.act("merge")
        del self.remote.proposed["another-file"]
        self.remote.extra = True
        self.assertEqual(self.fetch(self.path)["state"], "conflict")

    def test_no_writes_for_stale_wrong_public_custom_or_offline(self):
        status = self.fetch(self.path)
        for name, origin, code in ((self.remote.name, False, 403), ("org/other", True, 400)):
            with self.assertRaises(HTTPError) as error:
                self.fetch(self.path + "/install", dict(name=name, token=status["token"]), origin=origin)
            self.assertEqual(error.exception.code, code)
        self.remote.base = "c" * 40
        with self.assertRaises(HTTPError):
            self.act("install", status)
        self.remote.meta["private"] = False
        self.assertFalse(self.fetch(self.path)["install"])
        self.remote.meta["private"] = True
        with patch.dict(self.remote.meta, visibility="internal"):
            self.assertFalse(self.fetch(self.path)["install"])
        self.remote.main[bundle.WORKFLOW] = "custom"
        self.assertEqual(self.fetch(self.path)["state"], "conflict")
        with self.assertRaises(HTTPError):
            self.act("install")
        self.remote.meta["node_id"] = "other"
        self.assertEqual(self.fetch(self.path)["state"], "unavailable")
        self.store.connect("offline/local", True)
        with self.assertRaises(HTTPError):
            self.fetch("repos/2/actions")
        self.assertFalse(self.remote.writes)

    def test_recheck_identity_and_visibility_between_writes(self):
        manager = actions.Actions(self.store.target(1), b"secret")
        self.assertTrue(manager.inspect()["install"])
        for changes in (dict(visibility="internal"), dict(node_id="other"), dict(archived=True)):
            with patch.dict(self.remote.meta, changes), self.assertRaises(github.GitHubError):
                manager.install()
        self.assertFalse(self.remote.writes)

    def test_partial_apply_permissions_and_stale_draft(self):
        self.remote.main.update(bundle.files())
        self.save()
        self.remote.policy = False
        self.assertFalse(self.fetch(self.path)["apply"])
        self.remote.policy = True
        self.remote.fail = "/actions/variables"
        status = self.fetch(self.path)
        self.assertIsNone(status["variables"])
        self.assertFalse(status["apply"])
        self.remote.fail = ""
        status = self.fetch(self.path)
        self.save(lines=9)
        with self.assertRaises(HTTPError):
            self.act("apply", status)
        status = self.fetch(self.path)
        self.remote.saved["ENVCERT_LABELS"] = "someone-edited"
        with self.assertRaises(HTTPError):
            self.act("apply", status)
        self.assertFalse(self.remote.writes)
        self.remote.fail = "ENVCERT_MIN_LINES"
        partial = self.act("apply")
        self.assertIn("error", partial)
        self.assertEqual(partial["variables"]["ENVCERT_REVIEW"], "false")
        self.assertEqual(partial["changes"], ["ENVCERT_REVIEW", "ENVCERT_MIN_LINES"])
        self.remote.fail = ""
        self.assertFalse(self.act("apply")["changes"])
        self.assertEqual(self.remote.saved["ENVCERT_REVIEW"], "true")

    def test_paid_generation_requires_separate_model_bound_approval(self):
        self.remote.saved[actions.MODEL] = "openai/example"
        self.remote.saved[actions.APPROVAL] = "v1/2/openai/example"
        self.assertFalse(self.fetch(self.path)["install"])
        del self.remote.saved[actions.APPROVAL]
        self.act("install")
        self.act("merge")
        self.save()
        status = self.act("apply")
        self.assertFalse(status["omp"]["enabled"])
        self.assertNotIn(actions.APPROVAL, self.remote.saved)
        self.assertNotIn("ENVCERT_OPENAI_API_KEY", json.dumps(status))
        with self.assertRaises(HTTPError):
            self.act("omp-on")
        self.remote.protected = False
        self.assertFalse(self.fetch(self.path)["omp-on"])
        self.remote.protected = True
        self.remote.fail = "/environments/envcert-omp/secrets/ENVCERT_OPENAI_API_KEY"
        self.assertFalse(self.fetch(self.path)["omp-on"])
        self.remote.fail = ""
        data = dict(name=self.remote.name, token=status["token"], model="openai/example", approve_paid=True)
        self.remote.saved[actions.MODEL] = "openai/other"
        with self.assertRaises(HTTPError):
            self.fetch(self.path + "/omp-on", data)
        self.remote.saved[actions.MODEL] = "openai/example"
        result = self.fetch(self.path + "/omp-on", data)
        self.assertTrue(result["omp"]["enabled"])
        self.assertEqual(self.remote.saved[actions.APPROVAL], "v1/2/openai/example")
        self.remote.saved[actions.MODEL] = "openai/different"
        self.assertFalse(self.fetch(self.path)["omp"]["enabled"])
        self.act("omp-off")
        self.assertEqual(self.remote.saved[actions.APPROVAL], "off")
