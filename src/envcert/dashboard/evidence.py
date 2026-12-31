"""Validate the data used for indexing and rendering untrusted review.json files."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import re

from ..review.github import reasons
from ..review_report import presentation as presentation

OUTCOMES = {"pass", "fail", "error", "missing", "skip"}


def timestamp(value):
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        raise ValueError("Expected a timestamp with a time zone.")
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _outcomes(data):
    return isinstance(data, dict) and all(
        isinstance(row, list) and len(row) == 2 and row[0] in OUTCOMES and isinstance(row[1], str)
        for row in data.values())


def validate(doc):
    try:
        if (doc["schema"] != 1 or doc["status"] not in ("reviewed", "skipped", "incomplete")
                or type(doc["number"]) is not int or not 0 < doc["number"] < 2**31
                or not isinstance(doc["title"], str)
                or not all(re.fullmatch(r"[0-9a-f]{40}", doc[k]) for k in ("head", "base"))):
            raise ValueError
        for key in ("tests", "variants", "suggestions", "gaps", "reasons", "issues", "targets", "packs", "test_files"):
            if not isinstance(doc.get(key, []), list):
                raise ValueError
        if doc["status"] == "reviewed" and not all(k in doc for k in ("tests", "variants", "gaps")):
            raise ValueError
        if not all(isinstance(doc.get(k, {}), dict) for k in ("contracts", "agent", "test_changes")):
            raise ValueError
        if not all(isinstance(doc.get("agent", {}).get(k, ""), str) for k in ("status", "detail")):
            raise ValueError
        if not all(isinstance(item, str) for key in ("gaps", "reasons", "targets", "packs", "test_files")
                   for item in doc.get(key, [])):
            raise ValueError
        if not all(type(n) is int for n in doc.get("issues", [])):
            raise ValueError
        if doc.get("stage", "measure") not in ("measure", "replay"):
            raise ValueError
        if "created_at" in doc:
            timestamp(doc["created_at"])
        for k in ("run_id", "run_attempt"):
            if k in doc and not re.fullmatch(r"[1-9][0-9]{0,19}", str(doc[k])):
                raise ValueError
        for test in doc.get("tests", []):
            if (not isinstance(test["name"], str) or not isinstance(test.get("detail", ""), str)
                    or not isinstance(test.get("change", ""), str) or test["base"] not in OUTCOMES
                    or test["head"] not in OUTCOMES):
                raise ValueError
        ids = set()
        for item in doc.get("variants", []):
            if (not all(isinstance(item[k], str) for k in ("id", "description", "target"))
                    or item["id"] in ids or item["status"] not in {"survived", "killed", "unknown", "equivalent"}
                    or not _outcomes(item.get("tests", {}))
                    or not all(isinstance(item.get(k, ""), str) for k in ("change", "detail", "witness"))):
                raise ValueError
            ids.add(item["id"])
        for item in doc.get("suggestions", []):
            if (not all(isinstance(item[k], str) for k in ("title", "rationale", "code"))
                    or not isinstance(item.get("detail", ""), str)
                    or item["status"] not in {"confirmed", "failed", "unverified"}
                    or item.get("base", "missing") not in OUTCOMES or item.get("head", "missing") not in OUTCOMES
                    or not isinstance(item.get("kills", []), list) or not set(item.get("kills", [])) <= ids
                    or not _outcomes(item.get("variants", {})) or not set(item.get("variants", {})) <= ids):
                raise ValueError
        if not all(isinstance(doc.get(k, ""), str) for k in ("repository", "runner")):
            raise ValueError
        return dict(Counter(item["status"] for item in doc.get("variants", [])))
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
        raise ValueError("Expected an EnvCert schema 1 review.json with PR, full commits and valid outcomes.") from None


def decision(repo, pr):
    if not repo["enabled"]:
        return "disabled", ["Local selection disabled"]
    if pr["state"] in ("closed", "merged"):
        return "closed", ["Only open pull requests are selected"]
    if pr["state"] == "unknown" or not pr.get("complete", True):
        return "unknown", ["Insufficient GitHub metadata for a selection decision"]
    threshold = repo["min_lines"]
    known = all(pr.get(k) is not None for k in ("additions", "deletions"))
    matches = reasons(pr, ",".join(repo["labels"]), threshold if known else 0)
    if matches:
        return "eligible", matches
    if threshold and not known:
        return "unknown", ["Line count unavailable"]
    return "skipped", ["No matching label or enabled line threshold"]
