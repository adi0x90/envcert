"""Explicit, previewed GitHub changes for one connected repository at a time."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import hmac
import json
from pathlib import PurePosixPath
import re
from urllib.parse import urlencode

from . import bundle, github

SWITCH = "ENVCERT_REVIEW"
KEYS = (SWITCH, "ENVCERT_LABELS", "ENVCERT_MIN_LINES")
MODEL = "ENVCERT_MODEL"
APPROVAL = "ENVCERT_OMP_APPROVAL"
TITLE = "Set up EnvCert advisory PR test review"
BODY = """Add the isolated v1 EnvCert runner and two workflows for selected Python PRs.

Review the vendored source and workflow permissions before merging. No external
EnvCert release is needed. The workflow reads ENVCERT_REVIEW, ENVCERT_LABELS
and ENVCERT_MIN_LINES. Apply these settings from the dashboard after merging.
Paid OMP generation starts off and requires a separate, model-specific opt-in.
"""


def _steps(current, draft):
    """Avoid running a mixture of new and old rules between separate API calls."""
    rules = [(key, draft[key]) for key in KEYS[1:] if current[key] != draft[key]]
    enabled = current[SWITCH]
    if enabled == "true" and not rules and draft[SWITCH] == "true":
        return []
    steps = [] if enabled == "false" else [(SWITCH, "false")]
    steps.extend(rules)
    if draft[SWITCH] == "true":
        steps.append((SWITCH, "true"))
    return steps


def _collision(tree, files):
    paths = {path.casefold() for path in files}
    parents = {str(p).casefold() for path in files for p in PurePosixPath(path).parents}
    for path, entry in tree.items():
        key = path.casefold()
        if (key in paths or (key in parents and entry["type"] != "tree")
                or key == bundle.ROOT or key.startswith(bundle.ROOT + "/")):
            return True
    return False


def _matches(tree, files, pinned=None):
    for path, text in files.items():
        entry = tree.get(path, {})
        expected = (pinned or {}).get(path, bundle.blob_id(text))
        if entry.get("mode") != "100644" or entry.get("type") != "blob" or entry.get("sha") != expected:
            return False
    return not any(path.startswith(bundle.ROOT + "/") and row["type"] != "tree" and path not in files
                   for path, row in tree.items())


class Actions:
    def __init__(self, target, secret):
        self.name, self.identity, self.draft = target
        self.secret = secret
        self.files = bundle.files()
        self.head = self.base = self.tree = ""
        self.plan = []
        self.remote = {}
        self.approval = ""
        self.result = dict(name=self.name, branch="", private=False, state="unavailable",
                           detail="", workflow=None, pr=None, files=list(self.files), setup_branch=bundle.BRANCH,
                           variables=None, draft=self.draft, changes=[], steps=[], warnings=[],
                           install=False, merge=False, apply=False, token="")
        self.result.update({"omp-on": False, "omp-off": False})

    def api(self, path, method="GET", data=None):
        if method != "GET":
            repo = self.metadata()
            if not github.private_active(repo) or repo["default_branch"] != self.result["branch"]:
                raise github.GitHubError("Repository visibility, status or default branch changed. Refresh GitHub.")
        return github._gh("repos/" + self.name + path, method=method, payload=data)

    def metadata(self):
        repo = self.api("")
        if repo["node_id"] != self.identity or repo["full_name"].casefold() != self.name.casefold():
            raise github.GitHubError("Repository identity changed. Reconnect under its current name.")
        return repo

    def variables(self, organization=False):
        path = "organization-variables" if organization else "variables"
        result = dict.fromkeys((*KEYS, MODEL, APPROVAL))
        for page in range(1, 11):
            data = self.api(f"/actions/{path}?per_page=100&page={page}")
            for v in data["variables"]:
                key = v["name"].upper()
                if key in result:
                    result[key] = v["value"]
            if page * 100 >= data["total_count"]:
                return result
        raise github.GitHubError("Too many Actions variables to verify the saved settings.")

    def omp_status(self, repo, writable):
        """Check metadata only. Never ask GitHub for a secret value."""
        s = self.result
        model = self.remote[MODEL] or ""
        valid = bool(re.fullmatch(r"openai/[A-Za-z0-9._-]{1,120}", model))
        self.approval = f"v1/{repo['id']}/{model}"
        value = self.remote[APPROVAL] or ""
        enabled = bool(value and value.casefold() == self.approval.casefold())
        s["omp"] = dict(model=model if valid else None, enabled=enabled, protected=False,
                        detail="Set ENVCERT_MODEL to an openai/model-id in GitHub repository variables.")
        s["omp-off"] = writable and value not in ("", "off")
        if not valid:
            return
        root = "/environments/envcert-omp"
        try:
            env = self.api(root)
            reviewers = any(rule["type"] == "required_reviewers" and rule.get("reviewers")
                            for rule in env.get("protection_rules", []))
            custom = (env.get("deployment_branch_policy") or {}).get("custom_branch_policies")
            if not reviewers or not custom:
                raise github.GitHubError("Require reviewers and restrict envcert-omp to the default branch.")
            policies = self.api(root + "/deployment-branch-policies")
            if (policies["total_count"] != 1 or policies["branch_policies"][0]["name"] != s["branch"]
                    or policies["branch_policies"][0].get("type", "branch") != "branch"
                    or any(c in s["branch"] for c in "*?[")):
                raise github.GitHubError("Allow only the exact default branch in envcert-omp.")
            meta = self.api(root + "/secrets/ENVCERT_OPENAI_API_KEY")
            if meta.get("name") != "ENVCERT_OPENAI_API_KEY":
                raise github.GitHubError("Missing environment secret.")
        except github.GitHubError:
            s["omp"]["detail"] = ("Verify envcert-omp has required reviewers, only the default branch, "
                                  "the environment key and Environments read access.")
            if enabled:
                s["warnings"].append("OMP approval exists but protections could not be verified. Disable OMP.")
            return
        s["omp"].update(protected=True, detail="GitHub environment protection and key metadata verified. Each run needs approval.")
        s["omp-on"] = bool(writable and not enabled and s["workflow"] == "active"
                           and s["actions_enabled"] is not False)

    def base_tree(self, branch):
        latest = self.api("/commits?" + urlencode(dict(sha=branch, per_page=1)))[0]
        self.base = latest["sha"]
        self.tree = latest["commit"]["tree"]["sha"]
        data = self.api(f"/git/trees/{self.tree}?recursive=1")
        if data["truncated"]:
            raise github.GitHubError("GitHub truncated the repository tree. Cannot verify all installation paths.")
        return {r["path"]: r for r in data["tree"] if r["path"].casefold().startswith(".github")}

    def pull(self, branch, repo):
        owner = self.name.split("/")[0]
        query = urlencode(dict(state="all", head=owner + ":" + bundle.BRANCH,
                               sort="created", direction="desc", per_page=100))
        pulls = self.api("/pulls?" + query)
        matching = [p for p in pulls if p["head"]["ref"] == bundle.BRANCH
                    and (p["head"].get("repo") or {}).get("id") == repo["id"]]
        if not matching:
            return None
        item = next((p for p in matching if p["state"] == "open"), matching[0])
        if item["state"] == "open":
            item = self.api(f"/pulls/{int(item['number'])}")
        methods = {"squash": "allow_squash_merge", "merge": "allow_merge_commit", "rebase": "allow_rebase_merge"}
        method = next((m for m, key in methods.items() if repo.get(key)), None)
        pr = dict(number=item["number"], state="merged" if item.get("merged_at") else item["state"],
                  head=item["head"]["sha"], method=method,
                  url=f"https://github.com/{self.name}/pull/{item['number']}")
        valid = (item["base"]["ref"] == branch and item["base"]["repo"]["id"] == repo["id"]
                 and item["head"]["ref"] == bundle.BRANCH and (item["head"].get("repo") or {}).get("id") == repo["id"])
        ready = (valid and method and not item.get("draft") and item.get("mergeable") is True
                 and item.get("mergeable_state") == "clean")
        return pr, valid, ready

    def owned_branch(self):
        # A reused branch must contain exactly our additions in one commit. Do
        # not update, force-push or merge a branch carrying someone else's work.
        diff = self.api(f"/compare/{self.base}...{self.head}")
        changed = diff.get("files", [])
        if (diff["total_commits"] != 1 or len(changed) != len(self.files)
                or diff["commits"][0]["sha"] != self.head
                or {f["filename"] for f in changed} != set(self.files)
                or any(f["status"] != "added" for f in changed)):
            return False
        tree = self.api(f"/git/trees/{self.head}?recursive=1")
        return not tree["truncated"] and _matches({r["path"]: r for r in tree["tree"]}, self.files)

    def inspect(self):
        s = self.result
        repo = self.metadata()
        branch = repo["default_branch"]
        s.update(branch=branch, private=repo["private"])
        warn = s["warnings"].append
        writable = github.private_active(repo)
        if not writable:
            warn("This dashboard only writes to private, unarchived repositories.")
        if branch == bundle.BRANCH:
            raise github.GitHubError("The setup branch is the default branch. Choose a different default in GitHub.")
        can_push = repo.get("permissions", {}).get("push", False)
        if not can_push:
            warn("Creating a setup PR requires Contents, Workflows and Pull requests write access.")
        with ThreadPoolExecutor(max_workers=6) as pool:
            tree = pool.submit(self.base_tree, branch)
            pull = pool.submit(self.pull, branch, repo)
            refs = pool.submit(self.api, "/git/matching-refs/heads/" + bundle.BRANCH)
            variables = pool.submit(self.variables)
            org = pool.submit(self.variables, True) if repo["owner"]["type"] == "Organization" else None
            policy = pool.submit(self.api, "/actions/permissions")
        try:
            policy_enabled = policy.result()["enabled"]
            if not policy_enabled:
                warn("Repository Actions are disabled. An administrator must enable them in GitHub.")
        except github.GitHubError:
            policy_enabled = None
            warn("Cannot confirm the repository Actions policy. Check Settings → Actions in GitHub.")
        s["actions_enabled"] = policy_enabled
        inherited = {}
        try:
            self.remote = variables.result()
            values = {k: self.remote[k] for k in KEYS}
            inherited = org.result() if org else {}
            s["variables"] = values
            s["changes"] = [key for key in KEYS if self.draft[key] != values[key]]
            self.plan = _steps(values, self.draft)
            s["steps"] = [f"Set {k} to {v}" for k, v in self.plan]
            if any(inherited.get(k) is not None and values[k] is None for k in KEYS):
                warn("Organization defaults exist. Applying here writes explicit repository overrides.")
        except github.GitHubError as exc:
            warn("Cannot verify Actions variables. Request Variables read access. " + str(exc))
        data = tree.result()
        pr, valid, ready = pull.result() or (None, False, False)
        s["pr"] = pr
        self.head = next((r["object"]["sha"] for r in refs.result()
                          if r["ref"] == "refs/heads/" + bundle.BRANCH), "")
        known = s["variables"] is not None
        active = None
        if known:
            switch = values[SWITCH] if values[SWITCH] is not None else inherited.get(SWITCH)
            active = (switch or "").lower() == "true"
        s["selection_enabled"] = active
        inherited_gate = self.remote.get(APPROVAL) is None and bool(inherited.get(APPROVAL))
        previous = any(_matches(data, self.files, blobs) for blobs in (bundle.PRIOR_RELEASE, bundle.PREVIOUS_BLOBS))
        if _matches(data, self.files) or previous:
            s.update(state="installed", detail="The EnvCert runner and workflows match the installation on " + branch + ".")
            if previous:
                s["detail"] = "Earlier v1 runner installed on " + branch + ". Deterministic settings are available."
                warn("Upgrade the runner through a reviewed PR before using hosted OMP. See the release guide.")
            try:
                workflow = self.api("/actions/workflows/" + bundle.WORKFLOW.split("/")[-1])
                if workflow["path"] != bundle.WORKFLOW:
                    raise github.GitHubError("Unexpected workflow path.")
                s["workflow"] = workflow["state"]
            except github.GitHubError:
                s["workflow"] = "unknown"
            if s["workflow"] != "active":
                warn("Check Actions read access and the workflow in GitHub. It may be disabled or still registering.")
            can_enable = s["workflow"] == "active" and policy_enabled is not False
            s["apply"] = bool(writable and known and self.plan and (can_enable or self.draft[SWITCH] == "false"))
            if known:
                self.omp_status(repo, writable)
                if previous:
                    s["omp-on"] = False
                    if s["omp"]["enabled"] and self.draft[SWITCH] == "true":
                        s["apply"] = False
                if inherited_gate:
                    s["warnings"].append("An organization OMP approval exists. Override it with Disable OMP first.")
                    s["omp-on"], s["omp-off"] = False, writable
                    s["apply"] = s["apply"] and self.draft[SWITCH] == "false"
                elif s["omp"]["enabled"] and self.draft[SWITCH] == "true":
                    warn("OMP is approved. Eligible PRs may send code to the model and incur costs after review.")
                    if not s["omp"]["protected"]:
                        s["apply"] = False
        elif (_collision(data, self.files) or ".github/actions/review/action.yml" in data
              and ".github/workflows/pr-review.yml" in data):
            s.update(state="conflict", detail="Existing workflow or runner files differ. Review them in GitHub. No files will be replaced.")
        elif ((pr and pr["state"] == "open" and (not valid or pr["head"] != self.head))
              or (self.head and not self.owned_branch())):
            s.update(state="conflict", detail="The setup branch or PR contains different changes. Resolve it in GitHub.")
        else:
            if active:
                warn("ENVCERT_REVIEW is already enabled. Set the repository variable to false in GitHub before installing.")
            previous_approval = inherited_gate or self.remote.get(APPROVAL) not in ("", None, "off")
            if previous_approval:
                warn("An existing OMP approval conflicts with setup. Set ENVCERT_OMP_APPROVAL to off in GitHub.")
            allowed = writable and can_push and known and not active and not previous_approval
            if allowed and github.missing_workflow_scope():
                warn("This GitHub CLI login lacks the workflow scope. Use a repository-scoped token with "
                     "Workflows write access or run gh auth refresh -h github.com -s workflow in Terminal. "
                     "The latter expands CLI access across repositories. Then refresh status.")
                allowed = False
            if pr and pr["state"] == "open":
                s.update(state="pending", detail="Review the setup PR and complete required GitHub checks.",
                         merge=bool(allowed and ready))
                if not ready:
                    warn("Merge in GitHub or refresh after reviews and checks complete. No branch rules will be bypassed.")
            else:
                state = "closed" if pr and pr["state"] == "closed" else "missing"
                detail = ("Reuse the verified setup branch to open a PR." if self.head else
                          "Add the self-contained runner and workflows in a setup PR. Review selection starts disabled.")
                s.update(state=state, detail=detail, install=bool(allowed))
        material = [s, self.identity, self.base, self.tree, self.head, self.remote, inherited,
                    {k: bundle.blob_id(v) for k, v in self.files.items()}]
        s["token"] = hmac.digest(self.secret, json.dumps(material, sort_keys=True).encode(), "sha256").hex()
        return s

    def install(self):
        if not self.head:
            entries = [dict(path=path, mode="100644", type="blob", content=text)
                       for path, text in self.files.items()]
            tree = self.api("/git/trees", "POST", dict(base_tree=self.tree, tree=entries))
            commit = self.api("/git/commits", "POST", dict(message=TITLE, tree=tree["sha"], parents=[self.base]))
            self.api("/git/refs", "POST", dict(ref="refs/heads/" + bundle.BRANCH, sha=commit["sha"]))
        self.api("/pulls", "POST", dict(base=self.result["branch"], head=bundle.BRANCH, title=TITLE, body=BODY))
        return "Setup PR opened. Review the changes before merging."

    def merge(self):
        pr = self.result["pr"]
        result = self.api(f"/pulls/{pr['number']}/merge", "PUT", dict(sha=self.head, merge_method=pr["method"]))
        if not result.get("merged"):
            raise github.GitHubError("GitHub did not merge the PR. Check branch rules, required approvals and checks.")
        return "Setup PR merged. Check the workflow status, then apply your saved settings."

    def write_variables(self, steps):
        expected = self.remote.copy()
        for key, value in steps:
            if self.variables() != expected:
                raise github.GitHubError("Variables changed during apply. Review the remaining changes.")
            path = "/actions/variables"
            payload = dict(name=key, value=value)
            if expected[key] is None:
                self.api(path, "POST", payload)
            else:
                self.api(path + "/" + key, "PATCH", payload)
            expected[key] = value
        if self.variables() != expected:
            raise github.GitHubError("Variable read-back differed. Refresh and review the remaining changes.")
        return "Saved settings verified on GitHub."


def status(store, rid, secret):
    manager = Actions(store.target(rid), secret)
    try:
        return manager.inspect()
    except github.GitHubError as exc:
        manager.result.update(state="unavailable", detail=str(exc), install=False, merge=False, apply=False)
        return manager.result


def execute(store, rid, secret, op, data):
    manager = Actions(store.target(rid), secret)
    if data.get("name") != manager.name or not isinstance(data.get("token"), str) or not data["token"].isascii():
        raise ValueError("Confirm the exact connected repository name and refresh the preview.")
    before = manager.inspect()
    if not hmac.compare_digest(before["token"], data["token"]):
        raise ValueError("The repository or settings changed. Refresh status and confirm again.")
    operations = {"install": manager.install, "merge": manager.merge,
                  "apply": lambda: manager.write_variables(manager.plan),
                  "omp-on": lambda: manager.write_variables([(APPROVAL, manager.approval)]),
                  "omp-off": lambda: manager.write_variables([(APPROVAL, "off")])}
    if op not in operations or not before[op]:
        raise ValueError("This operation is unavailable. Refresh GitHub status and review the requirements.")
    if op == "omp-on" and (data.get("model") != before["omp"]["model"] or data.get("approve_paid") is not True):
        raise ValueError("Explicit approval of the selected paid model is required.")
    try:
        message = operations[op]()
        key = "message"
    except github.GitHubError as exc:
        key = "error"
        hint = {"install": "Check Contents, Workflows and Pull requests write access.",
                "merge": "Check required reviews, checks and branch rules.",
                "apply": "Check Variables write access and review the remaining changes."}
        message = f"GitHub {op} was not confirmed. Some changes may have succeeded. {exc} {hint.get(op, hint['apply'])}"
    after = status(store, rid, secret)
    if after["state"] == "unavailable":
        key, message = "error", "Could not verify GitHub after the request. Refresh status before retrying."
    elif key == "message" and ((op == "install" and after["state"] != "pending")
                               or (op == "merge" and after["state"] != "installed")
                               or (op == "apply" and after["variables"] != after["draft"])
                               or (op.startswith("omp-") and after.get("omp", {}).get("enabled") != (op == "omp-on"))):
        key, message = "error", "GitHub accepted the request but the expected changes are not visible. Refresh status."
    after[key] = message
    return after
