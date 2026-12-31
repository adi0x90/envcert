"""SQLite history. Sync refreshes PR facts without rewriting earlier evidence."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import stat
from pathlib import Path
import sqlite3

from ..util import read_json, utc_now_iso
from . import github
from .evidence import decision, presentation, timestamp, validate

SCHEMA = """
CREATE TABLE IF NOT EXISTS repos (
  id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE NOT NULL,
  kind TEXT NOT NULL, identity TEXT UNIQUE,
  enabled INTEGER NOT NULL DEFAULT 0, labels TEXT NOT NULL DEFAULT '["envcert"]',
  min_lines INTEGER NOT NULL DEFAULT 0, synced_at TEXT, notice TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS access_grants (
  digest TEXT PRIMARY KEY, instance TEXT NOT NULL, role TEXT NOT NULL,
  repo INTEGER REFERENCES repos(id), expires INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
  repo INTEGER PRIMARY KEY REFERENCES repos(id), cursor TEXT
);
CREATE TABLE IF NOT EXISTS paid_requests (
  confirmation TEXT PRIMARY KEY, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS pulls (
  repo INTEGER REFERENCES repos(id), number INTEGER, data TEXT NOT NULL,
  PRIMARY KEY(repo, number)
);
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, repo INTEGER, number INTEGER, run_key TEXT NOT NULL,
  artifact INTEGER, digest TEXT NOT NULL, meta TEXT NOT NULL, doc TEXT NOT NULL,
  FOREIGN KEY(repo, number) REFERENCES pulls(repo, number),
  UNIQUE(repo, number, run_key), UNIQUE(repo, artifact)
);
"""


def _repo(db, rid):
    row = db.execute("SELECT * FROM repos WHERE id=?", (rid,)).fetchone()
    if row is None:
        raise LookupError("Repository not found.")
    return dict(id=rid, name=row["name"], sample=row["kind"] == "sample", local=row["kind"] == "local",
                enabled=bool(row["enabled"]), labels=json.loads(row["labels"]), min_lines=row["min_lines"],
                synced_at=row["synced_at"], notice=row["notice"])


def _pull(db, rid, pr):
    db.execute("""INSERT INTO pulls VALUES(?,?,?) ON CONFLICT(repo, number)
                  DO UPDATE SET data=excluded.data""", (rid, pr["number"], json.dumps(pr)))


def _test_counts(meta, doc):
    meta["tests"] = len(presentation(doc).get("tests", []))
    meta["diagnostics"] = len(doc.get("tests", [])) - meta["tests"]


def _import(db, rid, doc, *, artifact_id=None, stage=None, run_id=None, created_at=None, historical=False):
    counts = validate(doc)
    repo = _repo(db, rid)
    number = doc["number"]
    if doc.get("repository") and doc["repository"].casefold() != repo["name"].casefold():
        raise ValueError("This review belongs to another repository.")
    if not repo["sample"] and doc.get("agent", {}).get("status") == "fixture":
        raise ValueError("Fixture evidence belongs in the separate sample workspace.")
    row = db.execute("SELECT data FROM pulls WHERE repo=? AND number=?", (rid, number)).fetchone()
    current = json.loads(row[0]) if row else None
    when = timestamp(doc.get("created_at") or created_at or utc_now_iso())
    local = repo["local"]
    if not local and not current:
        raise ValueError("PR not found in this repository. Sync its history first.")
    if not local and not repo["sample"] and not artifact_id and not doc.get("repository"):
        matches = db.execute("""SELECT p.repo FROM pulls p JOIN repos r ON p.repo=r.id
                                WHERE r.kind='github' AND p.number=? AND json_extract(p.data,'$.head')=?""",
                             (number, doc["head"])).fetchall()
        if current["head"] != doc["head"] or len(matches) != 1:
            raise ValueError("Legacy JSON must match one current PR head or include repository provenance.")
    raw = json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False)
    digest = hashlib.sha256(raw.encode()).hexdigest()
    stage = stage or doc.get("stage") or ("replay" if doc.get("suggestions") else "measure")
    run_id = str(run_id or doc.get("run_id", ""))
    attempt = str(doc.get("run_attempt", "1"))
    key = f"{run_id}/{attempt}/{stage}" if run_id else digest
    previous = db.execute("SELECT * FROM runs WHERE repo=? AND number=? AND run_key=?",
                          (rid, number, key)).fetchone()
    # A legacy file may have been imported before the corresponding Actions
    # artifact was available. Reconcile that record without merging two real runs.
    if not previous and "run_id" not in doc:
        previous = db.execute("""SELECT * FROM runs WHERE repo=? AND number=? AND digest=?
                                AND (artifact IS NULL OR ? IS NULL)""",
                              (rid, number, digest, artifact_id)).fetchone()
    if previous and previous["digest"] != digest:
        raise ValueError("This run, attempt and stage already contain different evidence.")
    if previous and (not artifact_id or previous["artifact"]):
        return False
    if local and (not current or when >= current["updated_at"]):
        _pull(db, rid, dict(number=number, title=doc["title"], head=doc["head"], state="unknown",
                            updated_at=when, labels=[], issues=[], additions=None, deletions=None))
    source = "Offline fixture" if repo["sample"] else "GitHub Actions" if artifact_id else "Local import"
    if historical:
        source = "Local OMP" if stage == "replay" else "Local replay"
    meta = dict(head=doc["head"], base=doc["base"], status=doc["status"], created_at=when, source=source,
                run_id=run_id, attempt=attempt, stage=stage, tests=len(doc.get("tests", [])),
                **{k: counts.get(k, 0) for k in ("survived", "killed", "unknown", "equivalent")})
    if source == "Local OMP":
        meta.update(measurement=doc["agent"]["measurement"], caught=doc["agent"]["caught"],
                    provider=doc["agent"].get("provider", "local"), model=doc["agent"].get("model"))
    _test_counts(meta, doc)
    if previous:
        db.execute("UPDATE runs SET artifact=?,meta=?,run_key=? WHERE id=?",
                   (artifact_id, json.dumps(meta), key, previous["id"]))
    else:
        db.execute("INSERT INTO runs(repo,number,run_key,artifact,digest,meta,doc) VALUES(?,?,?,?,?,?,?)",
                   (rid, number, key, artifact_id, digest, json.dumps(meta), raw))
    return True


class Store:
    def __init__(self, path: Path):
        self.path = path.expanduser()
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            self.path.touch(mode=0o600, exist_ok=False)
        except FileExistsError:
            pass
        info = self.path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Choose a regular workspace database file.")
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o600:
            raise ValueError("The workspace database must be owned by this account with permissions 0600.")
        with self.db() as db:
            db.executescript(SCHEMA)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                yield db
        finally:
            db.close()

    def claim_paid_request(self, confirmation):
        """Consume an approval before queueing, including across restarts."""
        with self.db() as db:
            cursor = db.execute("INSERT OR IGNORE INTO paid_requests VALUES (?,?)", (confirmation, utc_now_iso()))
            if not cursor.rowcount:
                raise ValueError("Paid approval already used. Check run history before confirming a new request.")

    def state(self, scope=None):
        with self.db() as db:
            db.execute("BEGIN")
            repos = {r[0]: _repo(db, r[0]) for r in db.execute(
                "SELECT id FROM repos WHERE ? IS NULL OR id=? ORDER BY id", (scope, scope))}
            for repo in repos.values():
                repo["has_more"] = False
            for rid, in db.execute("SELECT repo FROM pages WHERE cursor IS NOT NULL AND (? IS NULL OR repo=?)", (scope, scope)):
                repos[rid]["has_more"] = True
            pulls = {}
            for row in db.execute("SELECT * FROM pulls WHERE ? IS NULL OR repo=?", (scope, scope)):
                repo = repos[row["repo"]]
                pr = json.loads(row["data"])
                pr["eligibility"], pr["reasons"] = decision(repo, pr)
                pr["runs"] = []
                pulls[row["repo"], row["number"]] = pr
                repo.setdefault("prs", []).append(pr)
            for row in db.execute("SELECT id,repo,number,meta FROM runs WHERE ? IS NULL OR repo=? ORDER BY id DESC",
                                  (scope, scope)):
                meta = dict(json.loads(row["meta"]), id=row["id"])
                if "diagnostics" not in meta:
                    raw = db.execute("SELECT doc FROM runs WHERE id=?", (row["id"],)).fetchone()[0]
                    _test_counts(meta, json.loads(raw))
                pulls[row["repo"], row["number"]]["runs"].append(meta)
            for repo in repos.values():
                repo.setdefault("prs", []).sort(key=lambda p: p["updated_at"], reverse=True)
                for pr in repo["prs"]:
                    pr["runs"].sort(key=lambda r: (r["created_at"], r["stage"]), reverse=True)
            return {"repos": list(repos.values())}

    def run(self, run, scope=None):
        with self.db() as db:
            row = db.execute("SELECT doc FROM runs WHERE id=? AND (? IS NULL OR repo=?)",
                             (run, scope, scope)).fetchone()
            if not row:
                raise LookupError("Run not found.")
            return json.loads(row[0])

    def generated_run(self, rid, number, run):
        with self.db() as db:
            row = db.execute("SELECT meta,doc FROM runs WHERE id=? AND repo=? AND number=?",
                             (run, rid, number)).fetchone()
            if not row or json.loads(row["meta"])["source"] != "Local OMP":
                raise ValueError("Choose a dashboard-generated OMP run for this PR.")
            doc = json.loads(row["doc"])
            if doc["agent"].get("protocol") != "independent-assertions":
                raise ValueError("Replay the assertions individually first.")
            return doc

    def remember_test_pr(self, run, number, selected):
        # Preserve the original report and its digest. Keep the GitHub link in dashboard metadata.
        with self.db() as db:
            db.execute("UPDATE runs SET meta=json_set(meta,'$.test_pr',json(?)) WHERE id=?",
                       (json.dumps(dict(number=number, selected=selected)), run))

    def settings(self, rid, data):
        labels, lines, enabled = data.get("labels"), data.get("min_lines"), data.get("enabled")
        if type(enabled) is not bool or type(lines) is not int or not 0 <= lines <= 10**9:
            raise ValueError("Choose enabled or disabled and a whole line threshold from 0 to 1000000000.")
        if (not isinstance(labels, list) or not 1 <= len(labels) <= 30 or any(
                not isinstance(label, str) or not label.strip() or not label.isprintable()
                or "," in label or len(label) > 50 for label in labels)):
            raise ValueError("Choose 1–30 nonempty labels of up to 50 characters each.")
        values = {label.strip().casefold(): label.strip() for label in labels}
        with self.db() as db:
            _repo(db, rid)
            db.execute("UPDATE repos SET enabled=?,labels=?,min_lines=? WHERE id=?",
                       (enabled, json.dumps(list(values.values())), lines, rid))
        return "Saved locally. GitHub settings are unchanged."

    def export(self, rid):
        with self.db() as db:
            repo = _repo(db, rid)
        return json.dumps({"ENVCERT_REVIEW": str(repo["enabled"]).lower(),
                           "ENVCERT_LABELS": ",".join(repo["labels"]),
                           "ENVCERT_MIN_LINES": str(repo["min_lines"])}, indent=2) + "\n"

    def target(self, rid):
        with self.db() as db:
            repo = _repo(db, rid)
            if repo["sample"] or repo["local"]:
                raise ValueError("Only a connected GitHub repository supports Actions setup.")
            identity = db.execute("SELECT identity FROM repos WHERE id=?", (rid,)).fetchone()[0]
        return repo["name"], identity, json.loads(self.export(rid))

    def historical_target(self, rid, number):
        with self.db() as db:
            row = db.execute("""SELECT name,identity,data FROM repos JOIN pulls ON repos.id=pulls.repo
                                WHERE repos.id=? AND kind='github' AND number=?""", (rid, number)).fetchone()
            if not row or (pr := json.loads(row["data"]))["state"] not in ("merged", "closed"):
                raise ValueError("Choose a synced merged or closed GitHub PR.")
            return row["name"], row["identity"], pr

    def measurement(self, rid, number, head, run):
        # Only server-produced measurements can authorize a replay, never an imported JSON file.
        with self.db() as db:
            row = db.execute("SELECT meta,doc FROM runs WHERE id=? AND repo=? AND number=?",
                             (run, rid, number)).fetchone()
            meta = json.loads(row["meta"]) if row else {}
            if (meta.get("source") != "Local replay" or meta["stage"] != "measure"
                    or meta["head"] != head or not meta["survived"]):
                raise ValueError("Choose a local measurement for this PR head with missed variants.")
            return json.loads(row["doc"])

    def saved_assertions(self, rid, number, measurement, run):
        with self.db() as db:
            row = db.execute("SELECT meta,doc FROM runs WHERE id=? AND repo=? AND number=?",
                             (run, rid, number)).fetchone()
            meta = json.loads(row["meta"]) if row else {}
            if meta.get("source") != "Local OMP" or meta.get("measurement") != measurement:
                raise ValueError("Choose an OMP run from this measurement.")
            doc = json.loads(row["doc"])
            if doc["agent"].get("protocol") not in ("assertions-v2", "independent-assertions") or not doc["suggestions"]:
                raise ValueError("This run has no reusable OMP assertions.")
            return dict(id=run, agent=doc["agent"], suggestions=doc["suggestions"])

    def save_history(self, rid, doc):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM pulls WHERE repo=? AND number=?", (rid, doc["number"])).fetchone()
            if not row or json.loads(row["data"])["head"] != doc["head"]:
                raise ValueError("The PR changed during review. Sync and retry.")
            if not _import(db, rid, doc, historical=True):
                raise ValueError("This historical result is already saved.")
            return db.execute("SELECT last_insert_rowid()").fetchone()[0]

    def seed(self, path):
        doc = read_json(path)
        validate(doc)
        if doc.get("agent", {}).get("status") != "fixture" or doc["number"] != 73 or doc.get("issues") != [42]:
            raise ValueError("Use the shipping demo's review.json for --sample.")
        with self.db() as db:
            db.execute("INSERT OR IGNORE INTO repos(name,kind,enabled) VALUES('sample/shipping','sample',1)")
            rid = db.execute("SELECT id FROM repos WHERE kind='sample'").fetchone()[0]
            _pull(db, rid, dict(number=73, head=doc["head"], title=doc["title"], state="open", labels=[],
                                issues=[dict(number=42, labels=["envcert"])], additions=14, deletions=1,
                                updated_at=doc.get("created_at", utc_now_iso())))
            baseline = path.with_name("baseline.json")
            if baseline.is_file():
                earlier = read_json(baseline)
                if all(earlier.get(k) == doc[k] for k in ("number", "base", "head")):
                    _import(db, rid, earlier)
            _import(db, rid, doc)

    def connect(self, name, local=False):
        name = github.slug(name)
        if name.casefold() == "sample/shipping" or type(local) is not bool:
            raise ValueError("Choose a valid repository outside the sample workspace.")
        with self.db() as db:
            row = db.execute("SELECT id,kind FROM repos WHERE name=?", (name,)).fetchone()
            if row:
                if (row["kind"] == "local") != local:
                    raise ValueError("A workspace of a different type already uses this repository name.")
                rid = row["id"]
            elif local:
                rid = db.execute("INSERT INTO repos(name,kind) VALUES(?,'local')", (name,)).lastrowid
            else:
                rid = None
        if local:
            return rid, "Local workspace ready. Import a review.json to see its history."
        return self.sync(rid, name)

    def sync(self, rid, name=None, *, older=False):
        cursor = None
        with self.db() as db:
            if older:
                page = db.execute("SELECT cursor FROM pages WHERE repo=?", (rid,)).fetchone()
                if not page or not page[0]:
                    raise ValueError("No earlier page is available.")
                cursor = page[0]
            if rid is not None:
                repo = _repo(db, rid)
                if repo["sample"] or repo["local"]:
                    raise ValueError("Only connected GitHub repositories support sync.")
                name = repo["name"]
            known = {r[0] for r in db.execute("SELECT artifact FROM runs WHERE repo=? AND artifact IS NOT NULL", (rid,))}
        snapshot = github.history(name, cursor) if older else github.history(name)
        if snapshot["name"].casefold() != name.casefold():
            raise ValueError("Repository renamed. Connect its current name separately.")
        artifacts, notes = github.artifacts(snapshot, known)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            identity = snapshot["identity"]
            db.execute("INSERT OR IGNORE INTO repos(name,kind,identity) VALUES(?,'github',?)", (snapshot["name"], identity))
            row = db.execute("SELECT * FROM repos WHERE name=?", (name,)).fetchone()
            if not row or row["identity"] != identity or (rid is not None and row["id"] != rid):
                raise ValueError("Repository identity changed. Stored history was left intact.")
            rid = row["id"]
            db.execute("INSERT OR REPLACE INTO pages(repo,cursor) VALUES(?,?)", (rid, snapshot.get("cursor")))
            for pr in snapshot["prs"]:
                _pull(db, rid, pr)
            count = 0
            for doc, info in artifacts:
                try:
                    count += _import(db, rid, doc, **info)
                except ValueError:
                    notes.append("A report could not be matched to this repository, PR or run.")
            db.execute("UPDATE repos SET synced_at=?,notice=? WHERE id=?",
                       (utc_now_iso(), " ".join(dict.fromkeys(notes)), rid))
        return rid, f"Synced {len(snapshot['prs'])} PRs. Added {count} review record{'s' if count != 1 else ''}."

    def ingest(self, rid, doc):
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if _repo(db, rid)["sample"]:
                raise ValueError("The sample workspace only accepts offline demo results.")
            added = _import(db, rid, doc)
        return "Review imported." if added else "Already imported. No duplicate added."
