"""Workspace and read-only access checks with a real loopback server."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from dashboard_client import pair, request
from envcert.dashboard import access, github
from envcert.dashboard.server import Server
from envcert.dashboard.store import Store
from test_dashboard import review


class TestAccess(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "workspace"
        self.store = Store(self.path)
        for name in ("org/red", "org/green"):
            rid, _ = self.store.connect(name, True)
            self.store.ingest(rid, review(repository=name, title=name))
        self.server = self.start(self.store)

    def start(self, store):
        server = Server(0, store)
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def denied(self, status, path, auth=None, data=None, server=None):
        with self.assertRaises(HTTPError) as failed:
            request(server or self.server, path, auth, data)
        self.assertEqual(failed.exception.code, status, path)

    def test_private_read_and_sign_out(self):
        for path in ("state", "history", "session", "runs/1", "runs/1/view", "runs/1/report",
                     "repos/1/export", "repos/1/actions", "repos/1/project"):
            self.denied(401, path)
        self.denied(401, "connect", data={})
        code = access.issue(self.store)
        auth = pair(self.server, code)
        self.denied(401, "pair", data={"code":code})
        for key, value in auth.items():
            self.denied(401, "state", {key:value})
        self.assertEqual(json.load(request(self.server, "session", auth))["role"], "operator")
        self.assertTrue(json.load(request(self.server, "logout", auth, {}))["locked"])
        self.denied(401, "state", auth)

    def test_viewer_is_scoped_by_database_membership(self):
        for repo in ("", "org/unknown"):
            with self.assertRaisesRegex(ValueError, "already connected"):
                access.issue(self.store, True, repo)
        viewer = pair(self.server, access.issue(self.store, True, "org/green"))
        with patch.object(github, "_gh", side_effect=AssertionError("viewer invoked GitHub")):
            state = json.load(request(self.server, "state", viewer))
            self.assertEqual([r["name"] for r in state["repos"]], ["org/green"])
            for suffix in ("", "/view", "/report"):
                self.denied(404, "runs/1" + suffix, viewer)
                self.assertIn(b"org/green", request(self.server, "runs/2" + suffix, viewer).read())
            for path in ("history", "repos/2/actions", "repos/2/project", "repos/2/export"):
                self.denied(403, path, viewer)
            for path in ("connect", "repos/2/settings", "repos/2/sync", "repos/2/import", "repos/2/older",
                         "repos/2/prs/73/review", "repos/2/actions/install", "repos/2/prs/73/runs/2/tests/create"):
                self.denied(403, path, viewer, {})

    def test_codes_and_sessions_expire_and_revoke(self):
        code = access.issue(self.store)
        session = pair(self.server)
        now = time.time()
        with patch.object(access.time, "time", return_value=now + access.PAIR_SECONDS + 1):
            self.denied(401, "pair", data=dict(code=code))
        with patch.object(access.time, "time", return_value=now + access.SESSION_SECONDS + 1):
            self.denied(401, "state", session)
        access.revoke(self.store)
        self.denied(401, "state", session)
        self.denied(401, "pair", data=dict(code=code))

    def test_concurrent_pairing_and_separate_workspaces(self):
        code = access.issue(self.store)
        separate = self.start(Store(self.path.with_name("other")))
        self.denied(401, "pair", data={"code":code}, server=separate)
        with ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(pair, self.server, code) for _ in range(2)]
        self.assertEqual([f.exception().code for f in futures if f.exception()], [401])
        auth, = [f.result() for f in futures if not f.exception()]
        self.denied(401, "state", auth, server=separate)
        restarted = self.start(Store(self.path))
        self.denied(401, "state", auth, server=restarted)
        self.assertEqual(len(json.load(request(restarted, "state", pair(restarted)))["repos"]), 2)

    def test_rejects_shared_database_permissions_and_links(self):
        self.path.chmod(0o644)
        with self.assertRaisesRegex(ValueError, "0600"):
            Store(self.path)
        link = self.path.with_name("link")
        link.symlink_to(self.path)
        with self.assertRaisesRegex(ValueError, "regular"):
            Store(link)
        alias = self.path.with_name("alias")
        alias.hardlink_to(self.path)
        with self.assertRaisesRegex(ValueError, "regular"):
            Store(alias)
