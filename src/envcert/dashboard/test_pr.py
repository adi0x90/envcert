"""Preview and propose selected dashboard-generated tests on a private repository."""
from __future__ import annotations

import ast
from difflib import unified_diff
import hmac
import json
from pathlib import Path, PurePosixPath
import re
import tempfile
import time
from urllib.parse import quote, urlencode

from ..review import engine
from . import bundle, github, history, local_omp, project


def _module(doc, selected):
    """Reconstruct the restricted assertions. Never accept code or a path from the client."""
    cases = doc["suggestions"]
    if (not isinstance(selected, list) or not 1 <= len(selected) <= 9
            or any(type(i) is not int or not 0 <= i < len(cases) for i in selected)
            or selected != sorted(set(selected))):
        raise ValueError("Choose one or more distinct tests from this run.")
    if any(cases[i]["head"] != "pass" for i in selected):
        raise ValueError("Only tests that passed on the original patch can be proposed.")

    targets = {}
    for variant in doc["variants"]:
        if variant["status"] == "survived":
            path, _ = variant["target"].rsplit(":", 1)
            module = path.removeprefix("src/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")
            targets[variant["target"]] = dict(module=module)
    for case in cases:
        for target, spec in targets.items():
            if case["title"].split(" · ")[0] == target.rsplit(":", 1)[1]:
                for exc in ("argparse.ArgumentTypeError", "ValueError"):
                    if f"\n        except {exc}:" in case["code"]:
                        spec["validation"] = exc
    rebuilt = local_omp.assertions("\n".join(s["code"] for s in cases), targets)
    if [s["code"] for s in cases] != [s["code"] for s in rebuilt]:
        raise ValueError("Could not reproduce these generated tests. Run OMP again.")

    imports, tests, symbols = {}, [], []
    standard = set()
    for i in selected:
        code = rebuilt[i]["code"]
        *header, fn = ast.parse(code).body
        for item in header:
            if isinstance(item, ast.Import):
                standard.add(ast.unparse(item))
            else:
                imports.setdefault(item.module, set()).add(item.names[0].name)
        tests.append("\n".join(code.splitlines()[fn.lineno - 1:]))
        symbols.append(fn.name)
    lines = sorted(standard) + ([""] if standard else [])
    for module, names in sorted(imports.items()):
        lines.append(f"from {module} import {', '.join(sorted(names))}")
    content = "\n\n\n".join(["\n".join(lines), *tests]) + "\n"
    parents = {str(PurePosixPath(p).parent) for p in doc["test_files"]}
    folder = next(iter(parents)) if len(parents) == 1 else "tests"
    if not re.fullmatch(r"tests?(?:/[A-Za-z_]\w*)*", folder, re.ASCII):
        folder = "tests"
    return f"{folder}/test_envcert_pr_{doc['number']}.py", content, symbols


class Proposal:
    def __init__(self, store, rid, number, run, data, projects=None):
        name, identity, pr = store.historical_target(rid, number)
        doc = store.generated_run(rid, number, run)
        if name != data.get("name") or doc["repository"] != name or doc["head"] != pr["head"]:
            raise ValueError("Repository or revision changed. Refresh and choose the current review.")
        selected = data.get("selected")
        self.path, self.code, self.symbols = _module(doc, selected)
        self.store, self.identity = store, identity
        self.name, self.number, self.run = github.slug(name), number, run
        self.image = doc["historical"]["image"]
        self.project = project.load(projects, self.name)
        self.project.require(doc)
        self.selected = selected
        self.branch = f"envcert/tests-pr-{number}"
        caught = len({key for i in selected for key in doc["suggestions"][i]["kills"]})
        tests = "test" if len(selected) == 1 else "tests"
        variants = "variant" if caught == 1 else "variants"
        self.plan = dict(name=name, run=run, number=number, selected=selected, path=self.path,
                         branch=self.branch, title=f"Add regression coverage for #{number}",
                         body=f"Add {len(selected)} regression {tests} for #{number}, selected from EnvCert's "
                              f"OMP review of `{doc['head'][:12]}`.\n\n"
                              f"The selection caught {caught} distinct synthetic {variants} that the original PR tests missed. "
                              "Please review the expected behavior.\n\n"
                              "EnvCert checked only the new test module against the target revision in offline Docker. "
                              "Please run the full suite in CI.")
        if self.project.info:
            self.plan["project"] = self.project.info
            self.plan["body"] += " The local checks used an operator-provided project profile."

    def api(self, path, data=None):
        if data is not None:
            self.target()
        return github._gh("repos/" + self.name + path, method="GET" if data is None else "POST", payload=data)

    def target(self):
        repo = self.api("")
        if repo["node_id"] != self.identity or repo["full_name"].casefold() != self.name.casefold():
            raise ValueError("Repository identity changed. Reconnect before opening a PR.")
        if not github.private_active(repo):
            raise ValueError("Test PRs require a private, active GitHub repository.")
        if not repo.get("permissions", {}).get("push"):
            raise ValueError("Creating a PR requires Contents and Pull requests write access.")
        branch = repo["default_branch"]
        if branch == self.branch:
            raise ValueError("The proposed branch is the default branch. Cannot continue.")
        ref = self.api("/git/ref/heads/" + quote(branch, safe="/"))
        if ref["ref"] != "refs/heads/" + branch:
            raise ValueError("Cannot confirm the current default branch.")
        target = dict(base=branch, sha=history._sha(ref["object"]["sha"]), repo_id=repo["id"])
        if "sha" in self.plan and any(self.plan[k] != v for k, v in target.items()):
            raise ValueError("Default branch advanced. Preview the selected tests again.")
        self.plan.update(target)

    def branch_head(self):
        refs = self.api("/git/matching-refs/heads/" + self.branch)
        return next((history._sha(r["object"]["sha"]) for r in refs if r["ref"] == "refs/heads/" + self.branch), None)

    def verify_commit(self, sha):
        commit = self.api("/commits/" + sha)
        files = commit.get("files", [])
        if (commit["sha"] != sha or [p["sha"] for p in commit["parents"]] != [self.plan["sha"]]
                or len(files) != 1 or files[0]["filename"] != self.path or files[0]["status"] != "added"
                or files[0]["sha"] != bundle.blob_id(self.code)):
            raise ValueError(f"{self.branch} contains other changes or has a different base. Nothing will be overwritten.")
        tree = self.api(f"/git/trees/{sha}?recursive=1")
        entry = next((row for row in tree["tree"] if row["path"] == self.path), {})
        if (tree["truncated"] or entry.get("mode") != "100644" or entry.get("type") != "blob"
                or entry.get("sha") != bundle.blob_id(self.code)):
            raise ValueError("Cannot verify a regular test file on the proposed branch. Check GitHub.")

    def pull(self):
        head = self.name.split("/")[0] + ":" + self.branch
        pulls = self.api("/pulls?" + urlencode(dict(state="all", head=head, per_page=100)))
        for pr in pulls:
            if (pr["head"]["ref"] == self.branch
                    and (pr["head"].get("repo") or {}).get("id") == self.plan["repo_id"]):
                return pr
        return None

    def confirm_pull(self, pr, sha):
        if (pr["state"] != "open" or not sha or pr["head"]["sha"] != sha
                or pr["base"].get("sha") != self.plan["sha"]
                or pr["head"]["ref"] != self.branch or pr["base"]["ref"] != self.plan["base"]
                or any((pr[k].get("repo") or {}).get("id") != self.plan["repo_id"] for k in ("base", "head"))):
            raise ValueError("An existing PR for this branch is closed or differs from the preview. Check it on GitHub.")
        return int(pr["number"])

    def signature(self, secret, expires):
        payload = json.dumps([self.identity, self.image, self.plan, self.code, expires], sort_keys=True).encode()
        return hmac.digest(secret, payload, "sha256").hex()

    def preview(self, secret):
        self.target()
        head = self.branch_head()
        if head:
            self.verify_commit(head)
        existing = self.pull()
        diff = unified_diff([], self.code.splitlines(), "/dev/null", "b/" + self.path, lineterm="")
        result = dict(self.plan, diff="\n".join(diff), reuse=bool(head), results=[], token="")
        if existing:
            return dict(result, existing=self.confirm_pull(existing, head))
        tree = self.api(f"/git/trees/{self.plan['sha']}?recursive=1")
        if tree["truncated"]:
            raise ValueError("Cannot verify a truncated tree. No PR can be created.")
        parents = {str(p).casefold() for p in PurePosixPath(self.path).parents}
        for entry in tree["tree"]:
            key = entry["path"].casefold()
            if key == self.path.casefold() or (key in parents and entry["type"] != "tree"):
                raise ValueError(f"{self.path} conflicts with an existing path. No files will be replaced.")
        if history._image(self.image) != self.image:
            raise ValueError("The original Docker image is unavailable.")
        with tempfile.TemporaryDirectory(prefix="envcert-test-pr-") as tmp:
            history._fetch(Path(tmp), self.name, self.plan["sha"])
            sources = engine.source.snapshot(Path(tmp), self.plan["sha"], self.project.files)
            actual = engine._tests({**sources, self.path: self.code}, [self.path], self.image)
        prefix = self.path[:-3].replace("/", ".") + "."
        result["results"] = [dict(name=k.removeprefix(prefix), status=v[0], note=v[1][:350])
                             for k, v in actual.items()]
        if set(actual) == {prefix + name for name in self.symbols} and all(v[0] == "pass" for v in actual.values()):
            result["expires"] = int(time.time()) + 600
            result["token"] = self.signature(secret, result["expires"])
        return result

    def create(self, secret, data):
        token, expires = data.get("token"), data.get("expires")
        if (not isinstance(token, str) or not token.isascii() or type(expires) is not int
                or expires < time.time() or data.get("confirm") != self.name):
            raise ValueError("Preview again and confirm the named repository.")
        self.target()
        if not hmac.compare_digest(token, self.signature(secret, expires)):
            raise ValueError("The selection or default branch changed. Preview again.")
        head = self.branch_head()
        existing = self.pull()
        if head:
            self.verify_commit(head)
        if not existing:
            if not head:
                base = self.api("/git/commits/" + self.plan["sha"])
                entry = dict(path=self.path, mode="100644", type="blob", content=self.code)
                tree = self.api("/git/trees", dict(base_tree=base["tree"]["sha"], tree=[entry]))
                commit = self.api("/git/commits", dict(tree=tree["sha"], parents=[self.plan["sha"]],
                                                       message=self.plan["title"]))
                head = history._sha(commit["sha"])
                self.verify_commit(head)
                self.api("/git/refs", dict(ref="refs/heads/" + self.branch, sha=head))
            if self.branch_head() != head:
                raise ValueError("Branch changed. Check GitHub before retrying.")
        try:
            if not existing:
                existing = self.api("/pulls", dict(head=self.branch, base=self.plan["base"],
                                                   title=self.plan["title"], body=self.plan["body"]))
            current = self.api(f"/pulls/{int(existing['number'])}")
            self.target()
            number = self.confirm_pull(current, head)
        except (ValueError, KeyError, TypeError) as exc:
            raise ValueError(f"PR creation unconfirmed. Check {self.branch} on GitHub before retrying. {exc}") from None
        self.store.remember_test_pr(self.run, number, self.selected)
        return dict(number=number, selected=self.selected)
