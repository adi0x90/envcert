"""Compare the same PR tests across revisions and challenge their sensitivity."""
from __future__ import annotations

import ast
from difflib import unified_diff
from pathlib import Path
from types import CodeType

from ..mutate import generate_mutants as _mutate
from ..packs import load_pack
from ..util import read_json
from . import sandbox, source
from .github import reasons
from .omp import validate


def _tests(tree, files, image):
    if not files:
        return {}
    try:
        return sandbox.run(tree, {"tests": files}, image)
    except (ValueError, OSError, RecursionError) as exc:
        return {"Test runner": ["error", str(exc)[:300]]}


def _compare(report, before, after):
    tests = report["tests"]
    for name in sorted(before.keys() | after.keys()):
        base, note = before.get(name, ("missing", ""))
        head, detail = after.get(name, ("missing", ""))
        evidence = [f"{rev}: {msg}" for rev, msg in (("Base", note), ("Patch", detail)) if msg]
        tests.append(dict(name=name, change=report["test_changes"].get(name, "unknown"),
                          base=base, head=head, detail="\n".join(evidence)))
    if not tests:
        return
    gaps = report["gaps"]
    if any(t["head"] == "fail" for t in tests):
        gaps.append("Resolve failing assertions on the proposed code before relying on the test suite.")
    if any(t[k] in ("error", "missing") for t in tests for k in ("base", "head")):
        report["status"] = "incomplete"
        gaps.append("Check collection, dependencies and setup. Errors and missing tests do not demonstrate a regression.")
    if any(t["head"] == "skip" for t in tests):
        gaps.append("Run the skipped tests under their required conditions.")
    if not any(t["base"] == "fail" and t["head"] == "pass" for t in tests):
        gaps.append("No assertion failed on base and passed on the patch. Add a case that reproduces the issue.")


def _normalized(code):
    # Ignore locations only. Preserve typed constants, nested code and exception tables.
    return code.replace(co_firstlineno=1, co_linetable=b"", co_consts=tuple(
        _normalized(c) if isinstance(c, CodeType) else c for c in code.co_consts))


def _equivalent(original: str, mutant: str) -> bool:
    return _normalized(compile(original, "module", "exec", dont_inherit=True)) == _normalized(
        compile(mutant, "module", "exec", dont_inherit=True))


def _probe(tree, path, node, image):
    if len(node.args.posonlyargs + node.args.args) != 1 or node.decorator_list:
        return {}
    inputs = [-1, 0, 1]
    for n in ast.walk(node):
        if isinstance(n, ast.Constant) and type(n.value) is int and abs(n.value) < 10**9:
            inputs.extend((n.value, n.value - 1, n.value + 1))
    try:
        return sandbox.run(tree, {"probe": [path, node.name, list(dict.fromkeys(inputs))[:18]]}, image)
    except (ValueError, OSError, RecursionError):
        return {}


def _outcome(after, actual):
    failures = [name for name, (status, _) in actual.items()
                if status == "fail" and after.get(name, ["missing"])[0] == "pass"]
    if failures:
        return "killed", "New assertion failure: " + failures[0]
    if not after:
        return "unknown", "No PR test exercised this variant."
    if after.keys() != actual.keys() or any(row[0] != "pass" for row in [*after.values(), *actual.values()]):
        return "unknown", "No clean, comparable pass on patch and variant. Inspect skips, failures or setup."
    return "survived", "All measured PR tests still passed."


def generate_mutants(original, name, max_mutants):
    """Bound mutation work by the function size even in a large module."""
    tree = ast.parse(original)
    size = sum(1 for _ in ast.walk(tree))
    if size <= 1500:
        return _mutate(original, name, max_mutants)
    if size > 30000:
        raise ValueError("module exceeds 30,000 syntax nodes")
    body = tree.body
    if "." in name:
        cls, name = name.split(".", 1)
        body = next(item.body for item in body if isinstance(item, ast.ClassDef) and item.name == cls)
    index = next(i for i, item in enumerate(body) if isinstance(item, ast.FunctionDef) and item.name == name)
    fn = body[index]
    if sum(1 for _ in ast.walk(fn)) > 1500:
        raise ValueError("function exceeds 1,500 syntax nodes")
    # The core generator copies a tree for each candidate. Only rebuild the
    # surrounding module for the small final selection sent to the sandbox.
    variants = _mutate(ast.unparse(fn), name, max_mutants)
    for variant in variants:
        body[index] = ast.parse(variant["source"]).body[0]
        variant["source"] = ast.unparse(tree) + "\n"
    return variants


def _variants(report, head, targets, after, image, limit):
    replay = {}
    for path, name, node in targets:
        target = f"{path}:{name}"
        original = head[path]
        try:
            variants = generate_mutants(original, name, max_mutants=limit)
        except ValueError as exc:
            report["gaps"].append(f"Skipped mutation of {target}. {exc}")
            continue
        baseline = ast.unparse(ast.parse(original)).splitlines()
        observations = None
        for mutant in variants:
            key = f"{len(report['variants']) + 1:02d} · {mutant['id']}"
            description = mutant["description"]
            if mutant["family"] == "boundary_shift":
                old, new = description.split()[-1].split("->")
                description = f"Move the boundary from {old} to {new}"
            delta = unified_diff(baseline, mutant["source"].splitlines(), n=0, lineterm="")
            change = "\n".join(line for line in delta if line.startswith(("- ", "+ ")))[:500]
            item = dict(id=key, target=target, description=description, change=change)
            report["variants"].append(item)
            if _equivalent(original, mutant["source"]):
                item.update(status="equivalent", detail="Identical compiled code apart from locations. No test credit.")
                continue
            tree = {**head, path: mutant["source"]}
            actual = _tests(tree, report["test_files"], image)
            status, detail = _outcome(after, actual)
            item.update(status=status, detail=detail, tests=actual)
            if status == "killed":
                continue
            replay[key] = tree
            if status != "survived" and after:
                continue
            if observations is None:
                observations = _probe(head, path, node, image) if "." not in name else {}
            other = _probe(tree, path, node, image) if observations else {}
            for x, value in observations.items():
                if x in other and value != other[x]:
                    difference = f"{name}({x}) returned {value} on the patch and {other[x]} on the variant."
                    item["detail"] += " " + difference
                    item["witness"] = difference
                    break
            else:
                item["detail"] += " No distinguishing input established. Equivalence is unresolved."
    witness = next((v["witness"] for v in report["variants"] if "witness" in v), None)
    if witness:
        report["gaps"].append(witness + " Confirm the intended result against the specification and assert it.")
    elif any(v["status"] == "survived" for v in report["variants"]):
        report["gaps"].append("Check survivors against the issue. A surviving variant alone does not prove a gap.")
    if any(v["status"] == "unknown" for v in report["variants"]) and after:
        report["gaps"].append("Some variants could not be scored. Inspect the recorded per-variant results.")
    return replay


def _suggestion(test, base, head, replay, image):
    row = dict(test, status="unverified", kills=[], base="missing", head="missing", variants={})
    path = "test_envcert_suggestion.py"
    if path in head or path in base:
        row["detail"] = "Generated module name conflicts with project file."
        return row
    try:
        body = ast.parse(test["code"]).body
    except (SyntaxError, ValueError, RecursionError):
        body = []
    cases = [n for n in body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]
    if len(cases) != 1 or not any(isinstance(n, ast.Assert) for n in ast.walk(cases[0])):
        row["detail"] = "Expected one test_ function containing an assertion. Review manually."
        return row

    def run_case(tree):
        result = _tests({**tree, path: test["code"]}, [path], image)
        expected = path[:-3] + "." + cases[0].name
        if list(result) != [expected]:
            return "error", "Expected exactly one collected test. " + next(iter(result.values()))[1]
        return result[expected]

    row["head"], note = run_case(head)
    if row["head"] != "pass":
        row["status"] = "failed" if row["head"] == "fail" else "unverified"
        row["detail"] = "Did not pass on the patch. Check the fix and expectation. " + note
        return row
    row["base"], note = run_case(base)
    for key, variant in replay.items():
        status, evidence = run_case(variant)
        row["variants"][key] = [status, evidence]
        if status == "fail":
            row["kills"].append(key)
    if row["kills"] or row["base"] == "fail":
        row["status"] = "confirmed"
        row["detail"] = "Confirmed a behavioral difference only. Check the expected result against the specification."
    else:
        row["detail"] = "Passed on the patch without demonstrating an assertion difference."
    if row["base"] == "error":
        row["detail"] += " Base error: " + note
    if any(v[0] in ("skip", "error") for v in row["variants"].values()):
        row["detail"] += " Some variant reruns were inconclusive."
    return row


def review(pr: dict, repo: Path, *, labels="envcert", min_lines=0, image=sandbox.IMAGE,
           limit=6, packs=(), proposals: Path | None = None, support=None):
    matches = reasons(pr, labels, min_lines)
    report = dict(schema=1, status="reviewed", title=pr["title"], number=pr["number"],
                  base=pr["base"], head=pr["head"], reasons=matches,
                  issues=[i["number"] for i in pr.get("issues", [])],
                  targets=[], test_files=[], tests=[], variants=[], gaps=[], suggestions=[],
                  packs=[], runner=f"Docker · {image} · no network",
                  agent=dict(status="disabled", detail="Deterministic review only."))
    if not matches:
        report.update(status="skipped", reasons=["No matching label or enabled line threshold."],
                      agent=dict(status="skipped", detail="PR not selected."))
        return report, None
    base = source.snapshot(repo, pr["base"], support, fixtures=False)
    head = source.snapshot(repo, pr["head"], support)
    targets, files = source.discover(base, head, report["gaps"])
    if not targets and not files:
        report["status"] = "incomplete"
    report["targets"] = [f"{path}:{name}" for path, name, _ in targets]
    report["test_files"] = files
    changes = report["test_changes"] = source.test_changes(base, head, files)
    if files and not any(change in ("added", "modified") for change in changes.values()):
        report["gaps"].append("Test files changed without a new or modified test body. Check coverage of this fix.")
    for name, change in changes.items():
        if change == "removed":
            report["gaps"].append(f"Test removed: {name}. Check for lost coverage.")
    # Apply the same PR test tree, including test helpers and deletions, on both sides.
    base = {k: v for k, v in base.items() if not source.test_path(k)}
    base.update({k: v for k, v in head.items() if source.test_path(k)})
    before, after = (_tests(tree, files, image) for tree in (base, head))
    _compare(report, before, after)
    if "Test runner" in before or "Test runner" in after:
        report["gaps"].insert(0, "Test run incomplete. Check runner diagnostics, Docker availability and output limits.")
        return report, None
    replay = _variants(report, head, targets, after, image, limit)
    contracts = {}
    for directory in packs:
        pack = load_pack(directory)
        target = pack["target_file"] + ":" + pack["function"]
        if target in report["targets"] and pack["contract"]:
            contracts[target] = str(pack["contract"])[:1500]
            report["packs"].append(f"{pack['name']} · contract for {target}")
    report["contracts"] = contracts
    if proposals:
        payload = read_json(proposals)
        if any(payload[key] != pr[key] for key in ("head", "base")):
            report["status"] = "incomplete"
            report["agent"] = dict(status="error", detail="Stale suggestions. Run review on matching commits.")
            return report, None
        report["agent"] = payload["agent"]
        if payload["agent"]["status"] == "error":
            report["status"] = "incomplete"
            report["gaps"].append(payload["agent"]["detail"])
        else:
            report["suggestions"] = [_suggestion(test, base, head, replay, image)
                                     for test in validate(payload)]
        return report, None
    if not targets or not report["gaps"]:
        report["agent"] = dict(status="skipped", detail="No supported target with an identified gap.")
        return report, None
    context = dict(base=pr["base"], head=pr["head"], title=pr["title"], body=pr.get("body", "")[:2000],
                   issues=[dict(number=i["number"], title=i.get("title", ""), body=i.get("body", "")[:2000])
                           for i in pr.get("issues", [])[:4]], contracts=contracts,
                   functions={f"{p}:{n}": ast.unparse(fn)[:2500] for p, n, fn in targets},
                   tests={p: head[p][:1500] for p in files[:4]},
                   outcomes=[{k: row[k] for k in ("name", "base", "head", "change")}
                             for row in report["tests"][:20]],
                   gaps=report["gaps"][:8],
                   variants=[{k: v[k] for k in ("target", "description", "detail", "change")}
                             for v in report["variants"] if v["status"] in ("survived", "unknown")])
    return report, context
