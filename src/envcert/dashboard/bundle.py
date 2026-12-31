"""Build an allowlisted, self-contained installation from trusted EnvCert files."""
from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = ".github/envcert-review/v1"
WORKFLOW = ".github/workflows/envcert-pr-review.yml"
REUSABLE = ".github/workflows/envcert-review-one.yml"
# Exact previous v1 installations only. Never accept a mix of versions.
PRIOR_RELEASE = {
    WORKFLOW: "66e1272a61e9028db49283e0b14e4c28de676dfe",
    REUSABLE: "2e1dc46f510aa59ca194c1b85a1100482ebbafe0",
    f"{ROOT}/envcert/review_report.py": "e8dd3558991cdd6b4d83897c534967953390379d",
    f"{ROOT}/envcert/review/engine.py": "6dfc9621f2462916a42f52870bfbfe6c1129377a",
    f"{ROOT}/envcert/review/source.py": "eb2c006efc16b7253ae35e26e27f8f1bb11542ac",
}
PREVIOUS_BLOBS = {**PRIOR_RELEASE, **{f"{ROOT}/envcert/review/{name}.py": sha for name, sha in {
    "command": "24aeb4e448c78750e7a46c191c2e5ecb48509c51",
    "engine": "6331da5ff059739cc8dd6bea9ddc6df7d0118c38",
    "omp": "c97bb4fa707a4c9be184a310cbac825fc441111d",
    "sandbox": "b67ea3f549b6cd22664970ee3c7156dcd0967c09",
}.items()}}
BRANCH = "envcert/setup-v1"
PACKAGE = Path(__file__).resolve().parents[1]
MODULES = ("__init__", "mutate", "packs", "runner", "stats", "util", "review_report",
           "review/__init__", "review/command", "review/engine", "review/github",
           "review/omp", "review/sandbox", "review/source", "review/worker")
ENTRY = '''"""Standalone entry point for the EnvCert review action."""
from argparse import ArgumentParser

from .review.command import add_parser, command

parser = ArgumentParser()
add_parser(parser.add_subparsers(required=True))
raise SystemExit(command(parser.parse_args()))
'''


def _template(name):
    templates = PACKAGE / "dashboard/templates"
    if templates.is_dir():
        path = templates / Path(name).name
    else:
        path = PACKAGE.parents[1] / name
    return path.read_text(encoding="utf-8")


def files():
    """Never include a target checkout, local configuration, tests or credentials."""
    def adapt(path):
        return (_template(path).replace(".github/workflows/review-one.yml", REUSABLE)
                .replace(".github/actions/review", f"{ROOT}/action")
                .replace("src/envcert", f"{ROOT}/envcert")
                .replace("github.workspace }}/src", "github.workspace }}/" + ROOT))

    workflow = adapt(".github/workflows/pr-review.yml")
    reusable = adapt(".github/workflows/review-one.yml")
    # A legacy ENVCERT_OMP=true is not consent for this installation. Bind
    # approval to this repository and model, before the protected job begins.
    gate = "vars.ENVCERT_OMP_APPROVAL == format('v1/{0}/{1}', github.repository_id, vars.ENVCERT_MODEL)"
    if reusable.count("vars.ENVCERT_OMP") != 2 or REUSABLE not in workflow:
        raise ValueError("EnvCert workflow templates need review before installation.")
    reusable = (reusable.replace("vars.ENVCERT_OMP == 'true'", gate)
                .replace("ENVCERT_OMP: ${{ vars.ENVCERT_OMP }}",
                         "ENVCERT_MODEL_ID: ${{ vars.ENVCERT_MODEL }}\n  ENVCERT_OMP: ${{ " + gate + " }}")
                .replace("MODEL: ${{ vars.ENVCERT_MODEL }}", "MODEL: ${{ env.ENVCERT_MODEL_ID }}"))
    result = {
        WORKFLOW: workflow, REUSABLE: reusable,
        f"{ROOT}/action/action.yml": adapt(".github/actions/review/action.yml"),
        f"{ROOT}/LICENSE": _template("LICENSE"), f"{ROOT}/envcert/__main__.py": ENTRY,
    }
    for module in MODULES:
        result[f"{ROOT}/envcert/{module}.py"] = (PACKAGE / f"{module}.py").read_text(encoding="utf-8")
    return result


def blob_id(content):
    raw = content.encode()
    return hashlib.sha1(f"blob {len(raw)}\0".encode() + raw, usedforsecurity=False).hexdigest()
