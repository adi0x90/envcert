"""GitHub transport, PR history and artifact reads through the local gh client."""
from __future__ import annotations

import io
import json
import os
import re
import subprocess
import zipfile
import zlib

from ..review.github import _nodes
from .bundle import WORKFLOW

MAX_BYTES = 8 * 1024 * 1024
REVIEW_PATHS = (".github/workflows/pr-review.yml", WORKFLOW)
QUERY = """
query($owner:String!, $name:String!, $cursor:String) {
  repository(owner:$owner, name:$name) {
    id databaseId nameWithOwner
    pullRequests(first:100, after:$cursor, orderBy:{field:UPDATED_AT, direction:DESC}) {
      pageInfo { hasNextPage endCursor }
      nodes {
        number title state headRefOid updatedAt additions deletions
        labels(first:50) { pageInfo { hasNextPage } nodes { name } }
        closingIssuesReferences(first:10) {
          pageInfo { hasNextPage }
          nodes {
            number repository { nameWithOwner }
            labels(first:50) { pageInfo { hasNextPage } nodes { name } }
          }
        }
      }
    }
  }
}
"""


class GitHubError(ValueError):
    pass


def private_active(repo):
    return (repo.get("visibility") == "private" and repo.get("private") is True
            and not repo.get("archived") and not repo.get("disabled"))


def slug(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Enter owner/repository.")
    name = value.strip().removeprefix("https://github.com/").rstrip("/").removesuffix(".git")
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,39}/[a-zA-Z0-9_.-]{1,100}", name) or name.split("/")[1] in (".", ".."):
        raise ValueError("Enter owner/repository or a github.com repository URL.")
    return name


def _gh(endpoint, *fields, binary=False, method=None, payload=None):
    # Never pass credentials to a browser or evaluate a repository-supplied command.
    env = {k: os.environ[k] for k in ("HOME", "PATH", "GH_CONFIG_DIR", "GH_TOKEN", "GITHUB_TOKEN",
                                      "XDG_CONFIG_HOME") if k in os.environ}
    env.update(GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1", GH_PAGER="cat")
    args = ["gh", "api", "--hostname", "github.com", endpoint, *fields]
    if method:
        args += ["--method", method]
    if payload is not None:
        args += ["--input", "-"]
    try:
        proc = subprocess.run(args, input=json.dumps(payload).encode() if payload is not None else b"",
                              capture_output=True, timeout=30, env=env)
    except (OSError, subprocess.TimeoutExpired):
        raise GitHubError("GitHub CLI unavailable or timed out. Check gh auth status and retry.") from None
    if proc.returncode:
        if method:
            # Never surface response bodies, variable values or authentication diagnostics.
            code = re.search(rb"HTTP ([0-9]{3})", proc.stderr)
            status = f" (HTTP {code[1].decode()})" if code else ""
            if method == "POST" and endpoint.endswith(("/git/refs", "/git/commits", "/git/trees")):
                response = (proc.stdout + proc.stderr).lower()
                if b"workflow" in response and (b"scope" in response or b"permission" in response):
                    raise GitHubError(
                        "GitHub rejected the workflow files. Grant Workflows write access for this repository "
                        "or authorize the workflow scope for GitHub CLI, then refresh and retry."
                    )
                stage = {"refs": "branch", "commits": "commit", "trees": "tree"}
                raise GitHubError(f"GitHub could not create the {stage[endpoint.rsplit('/', 1)[1]]}{status}.")
            raise GitHubError(f"GitHub {method} failed{status}. Check gh auth status, permissions and repository rules.")
        raise GitHubError("GitHub read failed. Check the repository, gh auth status and read access.")
    if method and not proc.stdout.strip():
        return {}
    if binary:
        return proc.stdout
    try:
        return json.loads(proc.stdout)
    except ValueError:
        raise GitHubError("Invalid response from GitHub CLI.") from None


def missing_workflow_scope():
    """Classic GitHub CLI sessions can create ordinary files but fail on workflow paths."""
    try:
        headers = _gh("user", "--include", "--jq", "empty", binary=True)
    except GitHubError:
        return False
    match = re.search(rb"(?im)^x-oauth-scopes:[ \t]*([^\r\n]+)", headers)
    if not match or not match[1].strip():
        # Fine-grained tokens and apps don't report classic OAuth scopes.
        return False
    return b"workflow" not in {item.strip() for item in match[1].lower().split(b",")}


def history(name: str, cursor=None) -> dict:
    owner, repo = slug(name).split("/")
    args = ["-f", "query=" + QUERY, "-f", "owner=" + owner, "-f", "name=" + repo]
    if cursor:
        args += ["-f", "cursor=" + cursor]
    data = _gh("graphql", *args)
    result = (data.get("data") or {}).get("repository")
    if not result or data.get("errors"):
        raise GitHubError("Unable to read PR history. Check GitHub repository, PR and issue read access.")
    name = slug(result["nameWithOwner"])
    pulls = []
    for row in result["pullRequests"]["nodes"]:
        links = row["closingIssuesReferences"]
        issues = []
        complete = True
        try:
            labels = [label["name"] for label in _nodes(row["labels"])]
            for issue in _nodes(links):
                if issue["repository"]["nameWithOwner"].casefold() == name.casefold():
                    issues.append(dict(number=issue["number"], labels=[
                        label["name"] for label in _nodes(issue["labels"])]))
        except (ValueError, TypeError):
            labels, issues, complete = [], [], False
        pulls.append(dict(number=row["number"], title=row["title"], state=row["state"].lower(),
                          head=row["headRefOid"], updated_at=row["updatedAt"], labels=labels, issues=issues,
                          additions=row["additions"], deletions=row["deletions"], complete=complete))
    page = result["pullRequests"]["pageInfo"]
    _attach_activity(name, result["databaseId"], pulls)
    return dict(name=name, identity=result["id"], database_id=result["databaseId"], prs=pulls,
                cursor=page["endCursor"] if page["hasNextPage"] else None)


def _attach_activity(name, repo_id, pulls):
    """A successful selector with no review artifact can still be a confirmed skip."""
    pending = {(pr["number"], pr["head"]): pr for pr in pulls if pr["state"] == "open"}
    if not pending:
        return
    endpoint = f"repos/{name}/actions/runs"
    try:
        rows = _gh(endpoint + "?event=pull_request_target&per_page=100")["workflow_runs"]
        checks = 0
        for run in rows:
            links = run.get("pull_requests") or []
            if (run["path"] not in REVIEW_PATHS or run["repository"]["id"] != repo_id
                    or run["event"] != "pull_request_target" or len(links) != 1
                    or links[0]["base"]["repo"]["id"] != repo_id
                    or links[0]["head"]["sha"] != run["head_sha"]):
                continue
            pr = pending.pop((links[0]["number"], run["head_sha"]), None)
            if not pr:
                continue
            rid = int(run["id"])
            status = run.get("conclusion") or run["status"]
            if status == "success" and checks < 5:
                checks += 1
                jobs = _gh(f"{endpoint}/{rid}/jobs")["jobs"]
                outcomes = {j["name"]: j["conclusion"] for j in jobs}
                if len(jobs) == 2 and outcomes == {"select": "success", "review": "skipped"}:
                    status = "review skipped"
            pr["activity"] = dict(id=rid, status=status)
    except (GitHubError, KeyError, TypeError, ValueError):
        # Partial or unavailable Actions metadata never proves a review ran.
        return


def unpack(data: bytes) -> dict:
    """Read exactly one bounded JSON member. Never extract HTML or archive paths."""
    try:
        if len(data) > MAX_BYTES:
            raise ValueError("Artifact too large.")
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = [member for member in archive.infolist() if member.filename == "review.json"]
            if len(members) != 1 or members[0].file_size > MAX_BYTES:
                raise ValueError("Missing, oversized or ambiguous review.json.")
            return json.loads(archive.read(members[0]))
    except (zipfile.BadZipFile, RuntimeError, OSError, zlib.error, ValueError) as exc:
        raise ValueError("Invalid EnvCert artifact.") from exc


def artifacts(snapshot, known):
    """Return matching reports and an explicit coverage note for this sync window."""
    name = snapshot["name"]
    result, notices = [], []
    try:
        page = _gh(f"repos/{name}/actions/artifacts?per_page=100")
    except GitHubError:
        return [], ["PRs synced. Actions history unavailable. Check Actions read access or import JSON."]
    if page["total_count"] > 100:
        notices.append("Only the 100 latest artifacts were checked.")
    skipped = 0
    downloads = 0
    runs = {}
    for artifact in page["artifacts"]:
        match = re.fullmatch(r"envcert-pr-([1-9][0-9]*)(-replay)?", artifact["name"])
        if not match or artifact["id"] in known:
            continue
        if artifact["expired"] or artifact["size_in_bytes"] > MAX_BYTES or downloads >= 20:
            skipped += 1
            continue
        downloads += 1
        try:
            run_id = int(artifact["workflow_run"]["id"])
            if run_id not in runs:
                runs[run_id] = _gh(f"repos/{name}/actions/runs/{run_id}")
            run = runs[run_id]
            if (run["id"] != run_id or run["repository"]["id"] != snapshot["database_id"]
                    or run["event"] not in ("pull_request_target", "issues")
                    or run["path"] not in REVIEW_PATHS):
                raise ValueError("Unexpected workflow.")
            data = _gh(f"repos/{name}/actions/artifacts/{int(artifact['id'])}/zip", binary=True)
            report = unpack(data)
            stage = "replay" if match[2] else "measure"
            if (not isinstance(report, dict) or report.get("number") != int(match[1])
                    or str(report.get("run_id", run_id)) != str(run_id)
                    or report.get("stage", stage) != stage):
                raise ValueError("Artifact identity mismatch.")
            result.append((report, dict(artifact_id=artifact["id"], stage=stage, run_id=str(run_id),
                                        created_at=artifact["created_at"])))
        except (KeyError, TypeError, ValueError):
            skipped += 1
    if skipped:
        notices.append(f"{skipped} matching artifacts expired, unavailable, outside the limit or invalid.")
    return result, notices
