"""Read-only GitHub bridge. Only PR numbers ever cross a matrix expression."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.request import Request, urlopen

from ..util import read_json, write_json


def reasons(pr: dict, labels: str = "envcert", min_lines: int = 0) -> list[str]:
    if min_lines < 0:
        raise ValueError("minimum lines must be positive or 0 (disabled)")
    wanted = {name.strip().casefold() for name in labels.split(",") if name.strip()}
    if not wanted and not min_lines:
        raise ValueError("configure labels or a positive minimum line count")
    matches = []
    for source, item in [("PR", pr)] + [(f"Issue #{i['number']}", i) for i in pr.get("issues", [])]:
        for label in item.get("labels", []):
            if label.casefold() in wanted:
                matches.append(f"{source} label · {label}")
    if min_lines:
        churn = pr["additions"] + pr["deletions"]
        if churn >= min_lines:
            matches.append(f"{churn} lines added or deleted (threshold {min_lines})")
    return matches


def _api(url: str, data: dict | None = None) -> dict:
    request = Request("https://api.github.com/" + url,
                      data=json.dumps(data).encode() if data else None,
                      headers={"Authorization": "Bearer " + os.environ["GH_TOKEN"],
                               "Content-Type": "application/json"})
    with urlopen(request, timeout=30) as response:
        result = json.load(response)
    if result.get("errors"):
        raise ValueError("GitHub metadata query failed. Check read permissions and linked issues.")
    return result


def _query(repo: str, number: int, field: str) -> dict:
    owner, name = repo.split("/")
    data = _api("graphql", {
        "query": "query($owner:String!, $name:String!, $n:Int!) {"
                 "repository(owner:$owner,name:$name) {" + field + "}}",
        "variables": {"owner": owner, "name": name, "n": number},
    })
    return data["data"]["repository"]


def _nodes(connection: dict) -> list:
    if connection["pageInfo"]["hasNextPage"]:
        raise ValueError("Too many linked items or labels for this pilot. Selection incomplete.")
    return connection["nodes"]


def candidates(repo: str, event: dict, labels: str) -> list[int]:
    if event["action"] in ("labeled", "unlabeled"):
        watched = {name.strip().casefold() for name in labels.split(",")}
        if event["label"]["name"].casefold() not in watched:
            return []
    if "pull_request" in event:
        return [int(event["pull_request"]["number"])]
    issue = _query(repo, int(event["issue"]["number"]), """
      issue(number:$n) {
        closedByPullRequestsReferences(first:20) {
          pageInfo { hasNextPage } nodes { number repository { nameWithOwner } }
        }
      }""")["issue"]
    return [int(p["number"]) for p in _nodes(issue["closedByPullRequestsReferences"])
            if p["repository"]["nameWithOwner"].casefold() == repo.casefold()]


def metadata(repo: str, number: int) -> dict:
    pr = _query(repo, number, """
      pullRequest(number:$n) {
        number title body state baseRefOid headRefOid additions deletions isCrossRepository
        labels(first:100) { pageInfo { hasNextPage } nodes { name } }
        closingIssuesReferences(first:20) {
          pageInfo { hasNextPage }
          nodes { number title body repository { nameWithOwner }
                  labels(first:100) { pageInfo { hasNextPage } nodes { name } } }
        }
      }""")["pullRequest"]
    issues = [i for i in _nodes(pr.pop("closingIssuesReferences"))
              if i.pop("repository")["nameWithOwner"].casefold() == repo.casefold()]
    for item in [pr, *issues]:
        item["labels"] = [label["name"] for label in _nodes(item["labels"])]
    return dict(pr, issues=issues, base=pr["baseRefOid"], head=pr["headRefOid"])


def _fetch(repo: str, pr: dict) -> None:
    # Compare with the common ancestor, so changes on the base branch aren't PR edits.
    pair = pr["base"] + "..." + pr["head"]
    pr["base"] = _api(f"repos/{repo}/compare/{pair}?per_page=1")["merge_base_commit"]["sha"]
    if not all(re.fullmatch("[0-9a-f]{40}", pr[k]) for k in ("base", "head")):
        raise ValueError("expected full commit IDs")
    subprocess.run(["git", "init", "--quiet", "--bare", "objects.git"], check=True)
    auth = base64.b64encode(("x-access-token:" + os.environ["GH_TOKEN"]).encode()).decode()
    subprocess.run(["git", "-C", "objects.git", "fetch", "--quiet", "--depth=1", "--no-tags",
                    f"https://github.com/{repo}.git", pr["base"], pr["head"]],
                   check=True, timeout=180, env={
                       "PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0",
                       "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.extraheader",
                       "GIT_CONFIG_VALUE_0": "AUTHORIZATION: basic " + auth,
                   })


def main() -> None:
    repo = os.environ["GITHUB_REPOSITORY"]
    labels = os.environ.get("ENVCERT_LABELS", "envcert")
    threshold = int(os.environ.get("ENVCERT_MIN_LINES", "0"))
    event = read_json(os.environ["GITHUB_EVENT_PATH"])
    with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
        if sys.argv[1] == "select":
            selected = []
            for number in candidates(repo, event, labels):
                pr = metadata(repo, number)
                if pr["state"] == "OPEN" and reasons(pr, labels, threshold):
                    selected.append(number)
            print("numbers=" + json.dumps(selected), file=output)
            if not selected:
                with Path(os.environ["GITHUB_STEP_SUMMARY"]).open("a") as summary:
                    print("### EnvCert · Skipped\nNo matching open PR for this event. No tests or agent ran.", file=summary)
        elif sys.argv[1] == "prepare":
            pr = metadata(repo, int(sys.argv[2]))
            if pr["state"] != "OPEN" or not reasons(pr, labels, threshold):
                print("PR closed or no longer selected. Skipping.")
                return
            _fetch(repo, pr)
            pr.update(repository=repo, run_id=os.environ["GITHUB_RUN_ID"],
                      run_attempt=os.environ["GITHUB_RUN_ATTEMPT"])
            write_json(Path("pr.json"), pr)
            print("selected=true", file=output)
            if not pr["isCrossRepository"]:
                print("internal=true", file=output)
        else:
            raise ValueError("expected select or prepare")


if __name__ == "__main__":
    main()
