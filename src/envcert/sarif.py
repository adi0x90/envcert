"""SARIF 2.1.0 emitters for audit and verify reports (stdlib only)."""

from __future__ import annotations

from typing import Any

SARIF_VERSION = "2.1.0"
SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"

RULES = [
    {
        "id": "ENVCERT001",
        "shortDescription": {"text": "Negative control survived the verifier (false accept)"},
        "fullDescription": {"text": "A known-bad or mutant candidate passed the security verifier. The verifier failed to catch this bypass class."},
    },
    {
        "id": "ENVCERT002",
        "shortDescription": {"text": "Positive control rejected or unmeasured by verifier"},
        "fullDescription": {"text": "A known-good positive control repair was rejected (false reject) or left unmeasured (UNKNOWN) by the verifier."},
    },
    {
        "id": "ENVCERT003",
        "shortDescription": {"text": "Patch refuted by mechanism or frozen-test gate"},
        "fullDescription": {"text": "The candidate failed a required verification check (held-out mechanism pack, frozen base tests, or test-integrity check)."},
    },
    {
        "id": "ENVCERT004",
        "shortDescription": {"text": "Gate unmeasured or verifier audit invalid"},
        "fullDescription": {"text": "The verifier or stamp could not establish a decision: UNKNOWN/timeout, uncertified calibration, stamp drift, or containment unavailable."},
    },
]


def _sarif(runs_results: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "envcert",
                        "version": "0.1.0",
                        "rules": RULES,
                    }
                },
                "results": runs_results,
            }
        ],
    }


def _result(rule_id: str, level: str, message: str, fingerprint: str, uri: str = "pack/pack.json") -> dict[str, Any]:
    return {
        "ruleId": rule_id,
        "level": level,
        "message": {"text": message},
        "partialFingerprints": {"envcert/v1": fingerprint},
        "locations": [
            {
                "physicalLocation": {
                    "artifactLocation": {"uri": uri.replace("\\", "/")},
                    "region": {"startLine": 1},
                }
            }
        ],
    }


def audit_to_sarif(audit: dict[str, Any]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    uri = "pack/pack.json"
    for c in audit.get("candidates", []):
        if c["truth"] == "bad" and c["verdict"] == "HOLDS":
            results.append(_result(
                "ENVCERT001", "warning",
                f"Negative control {c['id']} ({c.get('description', '')}) passed the verifier ({audit['verifier']['cmd']}).",
                f"audit-neg:{c['id']}", uri,
            ))
        elif c["truth"] == "valid" and c["verdict"] != "HOLDS":
            results.append(_result(
                "ENVCERT002", "error",
                f"Positive control {c['id']} returned {c['verdict']} (expected HOLDS).",
                f"audit-pos:{c['id']}", uri,
            ))
    for failure in audit.get("calibration_failures", []):
        results.append(_result("ENVCERT004", "error", f"Calibration failure: {failure}", f"cal:{failure}", uri))
    return _sarif(results)


def verify_to_sarif(verdict: dict[str, Any]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    overall = verdict.get("verdict")
    if overall == "REFUTED":
        rule, level = "ENVCERT003", "error"
    elif overall == "INCONCLUSIVE":
        rule, level = "ENVCERT004", "error"
    else:
        rule, level = "", "none"
    for r in verdict.get("reasons", []):
        if not rule:
            continue
        results.append(_result(rule, level, r, f"verify:{rule}:{r[:80]}", "pack/pack.json"))
    for check in verdict.get("checks", []):
        if check.get("verdict") == "VIOLATED" and overall != "REFUTED":
            results.append(_result("ENVCERT003", "error", f"Check {check['name']} failed: {check.get('detail', '')}", f"check:{check['name']}"))
    return _sarif(results)
