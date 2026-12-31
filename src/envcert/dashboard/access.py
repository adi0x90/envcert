"""Short-lived local pairing, scoped to a workspace and a running dashboard."""
from __future__ import annotations

import hashlib
from http.cookies import CookieError, SimpleCookie
import re
import secrets
import time

PAIR_SECONDS = 300
SESSION_SECONDS = 8 * 3600


def _digest(text):
    return hashlib.sha256(text.encode("ascii")).hexdigest()


def issue(store, viewer=False, repository=None):
    """Only the CLI can issue a code. Persist a digest, never the code."""
    if repository is not None and not viewer:
        raise ValueError("Use --viewer with --repository to restrict read access.")
    code = secrets.token_urlsafe(18)
    now = int(time.time())
    with store.db() as db:
        rid = None
        if repository is not None:
            repo = db.execute("SELECT id FROM repos WHERE name=?", (repository,)).fetchone()
            if not repo:
                raise ValueError("Choose a repository already connected to this workspace.")
            rid = repo[0]
        db.execute("DELETE FROM access_grants WHERE expires<=?", (now,))
        db.execute("INSERT INTO access_grants VALUES (?, '', ?, ?, ?)",
                   (_digest(code), "viewer" if viewer else "operator", rid, now + PAIR_SECONDS))
    return code


def revoke(store):
    with store.db() as db:
        db.execute("DELETE FROM access_grants")


def cookie_name(nonce):
    return "envcert_" + _digest(nonce)[:24]


class Access:
    def __init__(self, store):
        self.store = store
        self.instance = secrets.token_hex(16)

    def pair(self, code):
        if not isinstance(code, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{24}", code):
            return None
        nonce, cookie = secrets.token_hex(16), secrets.token_hex(32)
        now = int(time.time())
        with self.store.db() as db:
            # A single conditional update consumes the code, including across processes.
            cursor = db.execute("""UPDATE access_grants SET digest=?, instance=?, expires=?
                                    WHERE digest=? AND instance='' AND expires>?""",
                                (_digest(nonce + cookie), self.instance, now + SESSION_SECONDS, _digest(code), now))
            if not cursor.rowcount:
                return None
        return nonce, cookie

    def authenticate(self, headers, logout=False):
        # Cookies are shared across loopback ports. Also require the tab's
        # origin-scoped nonce, which is never sent in a URL or a cookie.
        nonce = headers.get("X-EnvCert-Tab", "")
        if not re.fullmatch(r"[0-9a-f]{32}", nonce):
            return None
        try:
            cookie = SimpleCookie(headers.get("Cookie", ""))[cookie_name(nonce)].value
        except (CookieError, KeyError):
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", cookie):
            return None
        digest = _digest(nonce + cookie)
        with self.store.db() as db:
            row = db.execute("""SELECT role,repo,expires FROM access_grants
                                WHERE digest=? AND instance=? AND expires>?""",
                             (digest, self.instance, int(time.time()))).fetchone()
            if row and logout:
                db.execute("DELETE FROM access_grants WHERE digest=?", (digest,))
            return dict(row) if row else None
