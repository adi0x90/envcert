"""Offline persistence, artifact attribution and live loopback HTTP checks."""
from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from envcert.dashboard import github
from envcert.dashboard.server import Server
from dashboard_client import pair
from envcert.dashboard.store import Store
from envcert.cli import main


def review(**changes):
    return dict({
        "schema": 1, "number": 73, "title": "Shipping", "base": "a" * 40, "head": "b" * 40,
        "created_at": "2026-01-01T00:00:00Z", "status": "reviewed", "gaps": [], "issues": [42],
        "tests": [dict(name="test_45", base="fail", head="pass")],
        "variants": [dict(id="one", target="f", description="Boundary", status="survived",
                          tests={"test_45": ["pass", ""]}),
                     dict(id="two", target="f", description="Invert", status="killed",
                          tests={"test_45": ["fail", "AssertionError"]})],
        "suggestions": [dict(status="confirmed", title="Try 49", rationale="Issue 42",
                             code="def test_49(): assert False", kills=["one"],
                             variants={"one": ["fail", "AssertionError"]})]
    }, **changes)


def snapshot(name="org/app", head="b" * 40):
    return dict(name=name, identity=name, database_id=7, cursor=None, prs=[
        dict(number=73, title="Latest title", state="open", updated_at="2026-02-01T00:00:00Z", head=head,
             labels=["bug"], issues=[dict(number=42, labels=["envcert"])], additions=8, deletions=2),
        dict(number=74, title="Other PR", state="merged", updated_at="2025-04-01T00:00:00Z",
             head="d" * 40, labels=[], issues=[], additions=80, deletions=200)])


def zipped(doc):
    stream = BytesIO()
    with zipfile.ZipFile(stream, "w") as f:
        f.writestr("review.json", json.dumps(doc))
        f.writestr("review.html", "<script>never load this</script>")
    return stream.getvalue()


class TestHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "history.db"
        self.store = Store(self.db)
        self.history = patch.object(github, "history", side_effect=snapshot)
        self.history.start()
        self.addCleanup(self.history.stop)
        self.gh = patch.object(github, "_gh", return_value=dict(total_count=0, artifacts=[]))
        self.api = self.gh.start()
        self.addCleanup(self.gh.stop)

    def test_sync_rules_revisions_and_restart(self):
        rid, _ = self.store.connect("org/app")
        report = review(repository="org/app", run_id="30", run_attempt="1")
        self.store.ingest(rid, report)
        self.store.ingest(rid, report)
        self.store.ingest(rid, dict(report, run_attempt="2"))
        self.assertEqual(self.store.state()["repos"][0]["prs"][0]["eligibility"], "disabled")
        for labels, lines, expected in [(["envcert"], 0, "Issue #42"), (["other"], 11, "No matching"),
                                       (["other"], 10, "threshold 10"), (["BUG"], 0, "PR label")]:
            self.store.settings(rid, dict(enabled=True, labels=labels, min_lines=lines))
            current, merged = Store(self.db).state()["repos"][0]["prs"]
            self.assertIn(expected, current["reasons"][0])
            self.assertEqual(merged["eligibility"], "closed")
            self.assertEqual(merged["runs"], [])
        with patch.object(github, "history", return_value=snapshot(head="c"*40)):
            self.store.sync(rid)
        repo, = Store(self.db).state()["repos"]
        self.assertEqual(len(repo["prs"]), 2)
        current = repo["prs"][0]
        self.assertEqual(current["head"], "c" * 40)
        self.assertEqual([r["attempt"] for r in current["runs"]], ["2", "1"])
        self.assertEqual(current["runs"][0]["head"], "b" * 40)
        doc = self.store.run(current["runs"][1]["id"])
        self.assertEqual(doc["variants"][1]["tests"]["test_45"][0], "fail")
        self.assertEqual(doc["suggestions"][0]["kills"], ["one"])
        self.assertEqual(json.loads(self.store.export(rid))["ENVCERT_LABELS"], "BUG")

    def test_same_pr_in_two_repos_never_merges(self):
        one, _ = self.store.connect("org/app")
        two, _ = self.store.connect("org/fork")
        for doc in (review(repository="org/other"), review(number=99), review(head="e"*40),
                    review(), review(agent={"status": "fixture"})):
            with self.assertRaises(ValueError):
                self.store.ingest(one, doc)
        self.store.ingest(two, review(repository="org/fork"))
        first, second = self.store.state()["repos"]
        self.assertEqual(first["prs"][0]["runs"], [])
        self.assertEqual(len(second["prs"][0]["runs"]), 1)
        with patch.object(github, "history", return_value=dict(snapshot(), identity="replacement")):
            with self.assertRaises(ValueError):
                self.store.sync(one)
        self.assertEqual([first, second], self.store.state()["repos"])

    def test_idempotent_actions_reconciliation_and_provenance_checks(self):
        rid, _ = self.store.connect("org/app")
        self.store.ingest(rid, review())
        rows = [dict(id=i, workflow_run=dict(id=i+500), name="envcert-pr-73", expired=i == 15,
                     size_in_bytes=2000, created_at="2026-01-02T00:00:00Z") for i in range(10, 16)]
        def respond(path, **kwargs):
            if path.endswith("per_page=100"):
                return dict(artifacts=rows, total_count=len(rows))
            if "/runs/" in path:
                i = int(path.split("/")[-1])
                return dict(id=i, repository=dict(id=7), event="issues",
                            path=".github/workflows/" + ("other.yml" if i == 511 else "pr-review.yml"))
            if path.endswith("/10/zip"):
                return zipped(review())
            if path.endswith("/12/zip"):
                return zipped(review(number=74))
            if path.endswith("/13/zip"):
                return zipped(review(run_id="500"))
            return zipped(review(repository="org/unrelated"))
        self.api.side_effect = respond
        self.store.sync(rid)
        self.store.sync(rid)
        self.store.ingest(rid, review())
        repo, = self.store.state()["repos"]
        run, = repo["prs"][0]["runs"]
        self.assertEqual(run["run_id"], "510")
        self.assertEqual(run["source"], "GitHub Actions")
        self.assertEqual(repo["prs"][1]["runs"], [])
        self.assertIn("invalid", repo["notice"])
        self.assertEqual(sum(c.args[0].endswith("/10/zip") for c in self.api.call_args_list), 1)

    def test_older_pages_survive_sync_without_overwriting_history(self):
        newest = dict(snapshot(), cursor="earlier")
        older = snapshot()
        older["prs"][0]["number"] = 3
        with patch.object(github, "history", side_effect=[newest, older, newest]) as history:
            rid, _ = self.store.connect("org/app")
            self.assertTrue(self.store.state()["repos"][0]["has_more"])
            Store(self.db).sync(rid, older=True)
            history.assert_called_with("org/app", "earlier")
            self.assertFalse(self.store.state()["repos"][0]["has_more"])
            self.store.sync(rid)
            self.assertEqual(len(self.store.state()["repos"][0]["prs"]), 3)

    def test_only_a_matched_selector_and_skipped_job_confirm_a_skip(self):
        prs = snapshot()["prs"]
        ref = dict(number=73, head=dict(sha="b"*40), base=dict(repo=dict(id=7)))
        run = dict(id=123, path=".github/workflows/envcert-pr-review.yml", event="pull_request_target",
                   head_sha="b"*40, repository=dict(id=7), pull_requests=[ref], conclusion="success")
        self.api.return_value = dict(workflow_runs=[dict(run, repository=dict(id=8)),
                                                   dict(run, head_sha="c"*40), dict(run, event="issues")])
        github._attach_activity("org/app", 7, prs)
        self.assertNotIn("activity", prs[0])
        for review, expected in [("success", "success"), ("skipped", "review skipped")]:
            jobs = [dict(name="select", conclusion="success"), dict(name="review", conclusion=review)]
            self.api.side_effect = [dict(workflow_runs=[run]), dict(jobs=jobs)]
            github._attach_activity("org/app", 7, prs)
            self.assertEqual(prs[0]["activity"], {"id":123, "status":expected})
            self.assertNotIn("activity", prs[1])
        self.api.side_effect = [dict(workflow_runs=[dict(run, conclusion="failure")])]
        github._attach_activity("org/app", 7, prs)
        self.assertEqual(prs[0]["activity"]["status"], "failure")

    def test_review_cli_keeps_measured_revision_and_action_identity(self):
        pr = dict(number=73, title="No selection", labels=[], issues=[], base="a"*40, head="b"*40,
                  repository="org/app", run_id="55", run_attempt="2")
        files = self.db.parent
        meta = files / "pr.json"
        meta.write_text(json.dumps(pr))
        self.assertEqual(main(["review", "--metadata", str(meta), "--labels", "quality", "--min-lines", "0",
                               "--out-dir", str(files / "report")]), 0)
        doc = json.loads((files / "report/review.json").read_text())
        for key in ("repository", "run_id", "run_attempt", "number", "base", "head"):
            self.assertEqual(doc[key], pr[key])
        self.assertEqual(doc["status"], "skipped")
        self.assertEqual(doc["stage"], "measure")
        rid, _ = self.store.connect("org/app")
        self.store.ingest(rid, doc)
        run, = self.store.state()["repos"][0]["prs"][0]["runs"]
        self.assertEqual((run["run_id"], run["attempt"], run["status"]), ("55", "2", "skipped"))

    def test_artifact_failure_keeps_pr_history(self):
        self.api.side_effect = github.GitHubError("No action permission")
        rid, _ = self.store.connect("org/app")
        self.assertIn("unavailable", self.store.state()["repos"][0]["notice"])
        before = self.store.state()
        with patch.object(github, "history", side_effect=github.GitHubError("offline")):
            with self.assertRaises(github.GitHubError):
                self.store.sync(rid)
        self.assertEqual(before, self.store.state())

    def test_validation_local_import_and_inert_report(self):
        rid, _ = self.store.connect("local/app", local=True)
        for doc in (None, review(variants=[{}]), review(schema=0), review(head="main"),
                    review(agent={"status": []}), review(variants=[]), review(tests=[{"base":"pass"}])):
            with self.assertRaises(ValueError):
                self.store.ingest(rid, doc)
        self.assertEqual(self.store.state()["repos"][0]["prs"], [])
        self.store.ingest(rid, review(title="</title><script>blocked</script>"))
        self.store.settings(rid, dict(enabled=True, min_lines=5, labels=["bug"]))
        row = self.store.state()["repos"][0]["prs"][0]
        self.assertEqual(row["eligibility"], "unknown")
        with self.assertRaises(ValueError):
            self.store.sync(rid)
        self.api.assert_not_called()
        for bad in ([], ["a\nb"], ["a,b"]):
            with self.assertRaises(ValueError):
                self.store.settings(rid, dict(labels=bad, enabled=True, min_lines=0))
        with self.assertRaises(ValueError):
            github.unpack(b"not a ZIP")

    def test_sample_is_separate_and_reseeding_keeps_rules(self):
        path = self.db.with_name("review.json")
        path.write_text(json.dumps(review(agent={"status": "fixture"})))
        self.store.seed(path)
        self.store.settings(1, dict(labels=["opt-in"], enabled=True, min_lines=0))
        self.store.seed(path)
        repo, = self.store.state()["repos"]
        self.assertTrue(repo["sample"])
        self.assertEqual(repo["prs"][0]["eligibility"], "skipped")
        self.assertEqual(len(repo["prs"][0]["runs"]), 1)
        with self.assertRaises(ValueError):
            self.store.ingest(1, review())
        with self.assertRaises(ValueError):
            self.store.connect("sample/shipping", True)

    def test_loopback_api_and_restart(self):
        def start():
            server = Server(0, Store(self.db))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            server.auth = pair(server)
            return server

        def post(url, data, **extra):
            return json.load(urlopen(Request(url, json.dumps(data).encode(),
                headers={**server.auth, "Origin":server.url, "Content-Type":"application/json", "X-EnvCert":"dashboard", **extra}), timeout=4))

        with start() as server:
            root = server.url + "/api/"
            self.assertEqual(post(root + "connect", {"name":"org/app"})["repo_id"], 1)
            post(root + "repos/1/settings", dict(enabled=True, labels=["bug"], min_lines=10))
            post(root + "repos/1/import", dict(report=review(title="<script>bad()</script>")))
            for headers in [{"Origin":"https://example.org"}, {"Host":"outside.invalid"}, {"X-EnvCert":"anything"}]:
                with self.assertRaises(HTTPError) as error:
                    post(root + "connect", {}, **headers)
                self.assertEqual(error.exception.code, 403)
            server.shutdown()
        with start() as server:
            self.assertIn("<title>EnvCert</title>", urlopen(server.url).read().decode())
            link = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
            self.assertIn("<title>EnvCert</title>", urlopen(Request(server.url, headers=link)).read().decode())
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(server.url + "/api/state", headers=link))
            self.assertEqual(error.exception.code, 403)
            state = json.load(urlopen(Request(server.url + "/api/state", headers=server.auth)))
            self.assertTrue(state["repos"][0]["enabled"])
            self.assertEqual(state["repos"][0]["prs"][0]["runs"][0]["survived"], 1)
            frame = urlopen(Request(server.url + "/api/runs/1/report", headers=server.auth))
            self.assertIn("sandbox", frame.headers["Content-Security-Policy"])
            self.assertIn("&lt;script&gt;bad()", frame.read().decode())
            self.assertEqual(json.load(urlopen(Request(server.url + "/api/repos/1/export", headers=server.auth)))["ENVCERT_MIN_LINES"], "10")
            server.shutdown()
