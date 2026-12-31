"""Explicit, read-only historical PR measurements. Never check out or import PR code."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import tempfile
from threading import Lock, Thread

from ..review import engine
from ..util import utc_now_iso
from . import github, local_omp
from .project import Project, load


def project_info(projects, name):
    return load(projects, name).info


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
        raise ValueError("Missing historical commit ID. Sync this PR and retry.")
    return value


def _image(tag):
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9./_:@-]*", tag):
        raise ValueError("Invalid local review image name.")
    try:
        raw = subprocess.check_output(["docker", "image", "inspect", "--format", "{{.Id}}", tag],
                                      stderr=subprocess.DEVNULL, timeout=10)
    except (OSError, subprocess.SubprocessError):
        raise ValueError(f"Start Docker and build or pull {tag} locally, then retry.") from None
    if not re.fullmatch(rb"sha256:[0-9a-f]{64}", raw.strip()):
        raise ValueError("Could not resolve the local Docker image.")
    return raw.strip().decode()


def _fetch(directory, name, base, head=None):
    # No repository config, hooks, submodules, checkout, or credential in argv/URL.
    env = {k: os.environ[k] for k in ("HOME", "PATH", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
                                      "XDG_CONFIG_HOME") if k in os.environ}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               GH_PROMPT_DISABLED="1", GIT_ALLOW_PROTOCOL="https")
    git = ["git", "-C", str(directory), "-c", "core.hooksPath=" + os.devnull]
    try:
        for command in (["init", "--bare", "--template="],
                        ["-c", "credential.helper=!gh auth git-credential",
                         "fetch", "--quiet", "--no-tags", "--no-recurse-submodules", "--depth=1",
                         f"https://github.com/{github.slug(name)}.git", _sha(base), *([_sha(head)] if head else [])]):
            subprocess.run([*git, *command], env=env, check=True, timeout=120, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        target = "both original commits" if head else "the default branch commit"
        raise ValueError(f"Could not fetch {target}. Check Git, gh read access and commit availability.") from None


def _revisions(name, identity, pr):
    api = f"repos/{github.slug(name)}"
    number = pr["number"]
    remote = github._gh(f"{api}/pulls/{number}", method="GET")
    repo = remote["base"]["repo"]
    head = _sha(remote["head"]["sha"])
    if (remote["number"] != number or repo["node_id"] != identity or repo["full_name"].casefold() != name.casefold()
            or remote["state"] != "closed" or bool(remote["merged_at"]) != (pr["state"] == "merged")
            or head != pr["head"]):
        raise ValueError("Repository, PR state or revision changed. Sync GitHub before running.")
    tip = _sha(remote["base"]["sha"])
    comparison = github._gh(f"{api}/compare/{tip}...{head}?per_page=1", method="GET")
    base = _sha(comparison["merge_base_commit"]["sha"])
    if base == head or not remote["additions"] + remote["deletions"]:
        raise ValueError("No distinct PR changes could be recovered from the historical merge base.")
    return remote, base, head


def measure(name, identity, pr, tag, progress, project=None):
    project = project or Project(None, {})
    if project.info:
        tag = project.info["image"]
    image = _image(tag)
    remote, base, head = _revisions(name, identity, pr)
    progress(f"Fetching {base[:8]} → {head[:8]}")
    with tempfile.TemporaryDirectory(prefix="envcert-history-") as tmp:
        directory = Path(tmp)
        _fetch(directory, name, base, head)
        progress(f"Checking tests and variants · {base[:8]} → {head[:8]}")
        # A deliberate manual request selects any nonempty diff, independently of automation rules.
        target = dict(pr, base=base, title=remote["title"], additions=remote["additions"], deletions=remote["deletions"])
        report, _ = engine.review(target, directory, labels="", min_lines=1, image=image, support=project.files)
    report.update(repository=name, created_at=utc_now_iso(), stage="measure",
                  runner=f"Local Docker · {tag} · {image[7:19]} · no network",
                  reasons=[f"Manual historical review · {pr['state']} PR"],
                  historical=dict(base_tip=remote["base"]["sha"], merged_at=remote["merged_at"], image=image))
    if project.info:
        report["historical"]["project"] = project.info
    for test in report["tests"]:
        # Pytest parameter IDs identify separate observations of one test body.
        if "[" in test["name"]:
            test["change"] = report["test_changes"].get(test["name"].split("[")[0], test["change"])
    return report


def generate(name, identity, pr, report, measurement, config, progress, saved=None, key=None, project=None):
    project = project or Project(None, {})
    project.require(report)
    remote, base, head = _revisions(name, identity, pr)
    if report["base"] != base or report["head"] != head or report["repository"] != name:
        raise ValueError("Revisions changed. Run a fresh local measurement first.")
    image = report["historical"]["image"]
    if _image(image) != image:
        raise ValueError("Original Docker image unavailable. Run a fresh local measurement first.")
    issues = []
    for number in ([] if saved else report["issues"][:2]):
        issue = github._gh(f"repos/{name}/issues/{number}", method="GET")
        issues.append(dict(number=number, title=issue["title"][:200], body=(issue.get("body") or "")[:1200]))
    progress(f"Rebuilding the missed variants at {head[:8]}")
    with tempfile.TemporaryDirectory(prefix="envcert-follow-up-") as tmp:
        _fetch(Path(tmp), name, base, head)
        return local_omp.follow_up(report, measurement, Path(tmp), remote.get("body") or "", issues, config,
                                   progress, saved, key, project.files)


class History:
    """Single local runner with a bounded queue. Only completed reports persist."""
    def __init__(self, store, image, omp_config=None, key=None, projects=None):
        self._key = key
        self.projects = projects
        self.omp = omp_config
        self.store = store
        self.image = image
        self.lock = Lock()
        self.jobs = {}
        self.queue = []

    def status(self):
        with self.lock:
            status = dict(image=self.image, omp=self.omp, jobs=list(self.jobs.values()))
            if self.projects is not None:
                status["projects"] = True
            return status

    def start(self, rid, number, data):
        name, identity, pr = self.store.historical_target(rid, number)
        expected = {"name": name, "head": _sha(pr["head"])}
        project = load(self.projects, name)
        if project.info:
            expected["project"] = project.info["sha256"]
        if data.get("project") != expected.get("project"):
            raise ValueError("Project inputs changed. Refresh the review and confirm again.")
        follow = "omp" in data or "saved" in data
        measurement = data.get("measurement")
        saved = None
        confirmation = None
        if "omp" in data:
            if not self.omp or data["omp"] != self.omp:
                raise ValueError("Confirm the configured OMP provider and model before generating tests.")
            expected["omp"] = self.omp
            if self.omp.get("provider") == "openrouter":
                confirmation = data.get("confirmation")
                if not isinstance(confirmation, str) or not re.fullmatch(
                        r"[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}", confirmation):
                    raise ValueError("Confirm a new paid request in the dashboard.")
                expected["confirmation"] = confirmation
        if follow and "measurement" in data:
            if type(measurement) is not int or not 0 < measurement < 2**63:
                raise ValueError("Invalid measurement ID.")
            project.require(self.store.measurement(rid, number, pr["head"], measurement))
            expected["measurement"] = measurement
            if "saved" in data and "omp" not in data:
                run = data["saved"]
                if type(run) is not int or not 0 < run < 2**63:
                    raise ValueError("Invalid run ID.")
                saved = self.store.saved_assertions(rid, number, measurement, run)
                expected["saved"] = run
        if data != expected:
            raise ValueError("Confirm the current repository and PR revision before running.")
        key = rid, number
        with self.lock:
            if self.jobs.get(key, {}).get("active"):
                return self.jobs[key]
            if len(self.queue) >= 5:
                raise ValueError("Local queue full. Wait for a review to finish and retry.")
            if confirmation:
                self.store.claim_paid_request(confirmation)
            job = dict(repo=rid, number=number, active=True, detail="Queued locally")
            self.jobs[key] = job
            self.queue.append((key, name, identity, pr, follow, measurement, saved, project))
            if len(self.queue) == 1:
                Thread(target=self._worker, daemon=True).start()
            return job

    def _worker(self):
        while True:
            with self.lock:
                key, name, identity, pr, follow, measurement, saved, project = self.queue[0]

            def progress(text):
                with self.lock:
                    self.jobs[key] = dict(self.jobs[key], detail=text)

            progress("Checking Docker and GitHub revisions")
            result = {}
            try:
                if measurement is None:
                    doc = measure(name, identity, pr, self.image, progress, project)
                    measurement = result["run"] = self.store.save_history(key[0], doc)
                else:
                    doc = self.store.measurement(*key, pr["head"], measurement)
                if follow and any(v["status"] == "survived" for v in doc["variants"]):
                    replay = generate(name, identity, pr, doc, measurement, self.omp, progress, saved, self._key, project)
                    result.update(run=self.store.save_history(key[0], replay), generated=True)
            except ValueError as exc:
                result["error"] = str(exc)[:300]
            except Exception:
                result["error"] = "Historical review failed. Check the repository, commits and Docker, then retry."
            with self.lock:
                self.jobs[key] = dict(repo=key[0], number=key[1], active=False, **result)
                self.queue.pop(0)
                if not self.queue:
                    return
