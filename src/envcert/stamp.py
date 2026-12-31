"""Two-level stamp issuance and drift validation.

Only one deployable stamp level exists: `verifier_calibrated`.
Integrity-only results never produce a deployable stamp: any failure returns a
`NOT_CERTIFIED` record with exit code 2.

Stamps are bound to:
  - exact pack file hashes (any edit/add/remove in pack invalidates the stamp)
  - pack certification policy hash and audited verifier command hashes
  - target file and function name, runner and (when pinned) image digest
  - expiry timestamp and stamp_sha256 self-hash
  - optional HMAC-SHA256 (`ENVCERT_SIGNING_KEY`) for authenticated CI stamps

Trust boundary note: without ENVCERT_SIGNING_KEY, hashes are tamper-evident
checksums, not signatures against an attacker who can recompute SHA-256. Set
ENVCERT_SIGNING_KEY in CI secrets (and require_hmac in verify) for keyed authenticity.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from pathlib import Path
from typing import Any

from .packs import diff_file_maps, evaluate_calibration, load_pack, pack_hash
from .util import parse_iso, sha256_obj, utc_after_iso, utc_now_iso

STAMP_LEVEL = "verifier_calibrated"


def _canonical_body(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in doc.items() if k not in ("stamp_sha256", "hmac_sha256")}


def compute_stamp_sha(doc: dict[str, Any]) -> str:
    return sha256_obj(_canonical_body(doc))


def _compute_hmac(doc_with_stamp_sha: dict[str, Any], key: str) -> str:
    payload = {k: v for k, v in doc_with_stamp_sha.items() if k != "hmac_sha256"}
    from .util import canonical_json

    return hmac.new(key.encode("utf-8"), canonical_json(payload).encode("utf-8"), hashlib.sha256).hexdigest()


def make_stamp(
    audit: dict[str, Any],
    pack_dir: Path,
    ttl_hours: int = 720,
    runner: str | None = None,
    image: str | None = None,
    image_digest: str | None = None,
    base_sha: str | None = None,
    pin_base_sha: bool = False,
    signing_key: str | None = None,
    require_containment: bool = False,
) -> tuple[dict[str, Any], int]:
    pack_dir = Path(pack_dir).resolve()
    try:
        cfg = load_pack(pack_dir)
    except Exception as exc:
        return _refusal(audit, f"cannot load pack.json: {exc}"), 2

    pack_h, files_now = pack_hash(pack_dir)
    reasons: list[str] = []

    recorded_ah = audit.get("audit_sha256")
    if not recorded_ah or audit.get("audit_sha256") != _audit_self_hash(audit):
        reasons.append("audit_sha256 mismatch (audit document edited after audit)")
    if audit.get("pack_sha256") != pack_h:
        reasons.append("pack contents changed since audit: " + ", ".join(diff_file_maps(audit.get("pack_files") or {}, files_now) or ["hash mismatch"]))
    if audit.get("policy", {}).get("min_kill_rate", 1) < cfg["policy"]["min_kill_rate"]:
        reasons.append("audit policy is weaker than pack.json policy minimum (not allowed)")
    if audit.get("target_file") != cfg["target_file"] or audit.get("function") != cfg["function"]:
        reasons.append("audit target_file/function does not match pack.json")

    summary = ((audit.get("summary") or {}).get("tier1")) or {}
    ok_cal, cal_fail = evaluate_calibration(summary, cfg["policy"])
    if not ok_cal:
        reasons.extend(f"recalculated from matrix: {x}" for x in cal_fail)
    if not (audit.get("pack_integrity") or {}).get("passed", True):
        reasons.append("pack integrity/leak checks did not pass at audit time")

    eff_stamp_runner = runner or audit["verifier"].get("runner", "local")
    if require_containment and eff_stamp_runner != "docker":
        reasons.append("require_containment requested but stamp runner is not docker")

    if reasons:
        return _refusal(audit, "; ".join(reasons)), 2

    key = signing_key if signing_key is not None else os.environ.get("ENVCERT_SIGNING_KEY")
    body: dict[str, Any] = {
        "stamp_version": "0.1",
        "level": STAMP_LEVEL,
        "pack": cfg["name"],
        "pack_sha256": pack_h,
        "pack_files": files_now,
        "policy_sha256": sha256_obj(cfg["policy"]),
        "audit_sha256": audit["audit_sha256"],
        "issued_at": utc_now_iso(),
        "expires": utc_after_iso(ttl_hours),
        "target_file": cfg["target_file"],
        "function": cfg["function"],
        "verifier": {
            "cmd": audit["verifier"]["cmd"],
            "cmd_sha256": audit["verifier"]["cmd_sha256"],
            "heldout_cmd": audit["verifier"].get("heldout_cmd"),
            "heldout_cmd_sha256": audit["verifier"].get("heldout_cmd_sha256"),
            "timeout_s": audit["verifier"]["timeout_s"],
            "seeds": audit["verifier"]["seeds"],
            "violated_exit_codes": audit["verifier"].get("violated_exit_codes", [1]),
        },
        "runner": eff_stamp_runner,
        "containment_assurance": "container_networkless" if eff_stamp_runner == "docker" else "unverified_local",
        "require_containment": bool(require_containment),
        "image": image or audit["verifier"].get("image") or cfg.get("image"),
        "image_digest": image_digest,
        "pin_base_sha": bool(pin_base_sha),
        "base_sha": base_sha,
        "provenance": {
            "audited_workspace_sha256": audit.get("workspace_sha256"),
            "reference_sha256": audit.get("reference_sha256"),
        },
        "certified_metrics": {
            "kill_rate": summary.get("kill_rate"),
            "kill_rate_wilson95": summary.get("kill_rate_wilson95"),
            "false_rejects": summary.get("false_rejects"),
            "n_bad": summary.get("n_bad"),
            "n_valid": summary.get("n_valid"),
            "decisive_coverage": summary.get("decisive_coverage"),
        },
    }
    body["stamp_sha256"] = compute_stamp_sha(body)
    if key:
        body["hmac_sha256"] = _compute_hmac(body, key)
    return body, 0


def _refusal(audit: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "stamp_version": "0.1",
        "level": "NOT_CERTIFIED",
        "pack": audit.get("pack"),
        "issued_at": utc_now_iso(),
        "refusal_reason": reason,
        "audit_sha256": audit.get("audit_sha256"),
    }


def _audit_self_hash(doc: dict[str, Any]) -> str:
    from .audit import audit_self_hash

    return audit_self_hash(doc)


def validate_stamp(
    stamp_doc: dict[str, Any],
    pack_dir: Path,
    runner: str,
    image: str | None = None,
    pin_base_sha: bool = False,
    current_base_sha: str | None = None,
    require_hmac: bool = False,
    signing_key: str | None = None,
) -> tuple[list[str], list[str]]:
    """Return (errors, notes). Non-empty errors must fail closed with exit 2."""
    errors: list[str] = []
    notes: list[str] = []
    pack_dir = Path(pack_dir).resolve()

    if not isinstance(stamp_doc, dict):
        return ["stamp document is not a JSON object"], notes

    if stamp_doc.get("level") != STAMP_LEVEL:
        errors.append(f"stamp level {stamp_doc.get('level')!r} is not deployable (expected {STAMP_LEVEL!r})")

    recorded = stamp_doc.get("stamp_sha256")
    if not recorded or recorded != compute_stamp_sha(stamp_doc):
        errors.append("stamp_sha256 mismatch (stamp edited after issue)")

    key = signing_key if signing_key is not None else os.environ.get("ENVCERT_SIGNING_KEY")
    has_hmac = "hmac_sha256" in stamp_doc
    if require_hmac and not has_hmac:
        errors.append("keyed HMAC required but stamp has no hmac_sha256")
    if has_hmac:
        if not key:
            errors.append("stamp carries hmac_sha256 but ENVCERT_SIGNING_KEY is not set")
        elif not hmac.compare_digest(str(stamp_doc["hmac_sha256"]), _compute_hmac(stamp_doc, key)):
            errors.append("stamp hmac_sha256 mismatch (forged or wrong signing key)")

    exp = stamp_doc.get("expires")
    if not exp:
        errors.append("stamp has no expiry timestamp")
    else:
        try:
            from datetime import datetime, timezone

            if parse_iso(str(exp)) < datetime.now(timezone.utc):
                errors.append(f"stamp expired at {exp}")
        except Exception as exc:
            errors.append(f"stamp expiry unparseable: {exp!r} ({exc})")

    try:
        cfg = load_pack(pack_dir)
        current_h, files_now = pack_hash(pack_dir)
        if stamp_doc.get("pack_sha256") != current_h or stamp_doc.get("pack_files") != files_now:
            diffs = diff_file_maps(stamp_doc.get("pack_files") or {}, files_now)
            errors.append("pack drifted from certified contents: " + (", ".join(diffs) or "hash mismatch"))
        if stamp_doc.get("policy_sha256") != sha256_obj(cfg["policy"]):
            errors.append("pack.json policy drifted from certified policy hash")
        # pack.json contents (including default tier1_cmd/heldout_cmd fields) are already bound by pack_files hashes.
        # The actual stamped commands are replayed by verify from stamp["verifier"].
        if stamp_doc.get("target_file") != cfg["target_file"] or stamp_doc.get("function") != cfg["function"]:
            errors.append("target_file/function mismatch between stamp and pack.json")
    except Exception as exc:
        errors.append(f"failed to validate pack against stamp: {exc}")

    stamped_runner = stamp_doc.get("runner", "local")
    if stamped_runner == "docker" and runner != "docker":
        errors.append(f"stamp requires runner=docker, got runner={runner}")
    if runner == "docker" and stamp_doc.get("image") and image and stamp_doc["image"] != image:
        errors.append(f"docker image differs from stamp: stamp={stamp_doc['image']!r}, requested={image!r}")
    if stamped_runner == "local" and runner == "docker":
        notes.append("running under stricter docker containment than the local runner recorded at audit")

    if pin_base_sha or stamp_doc.get("pin_base_sha"):
        expected_base = stamp_doc.get("base_sha")
        if not expected_base or not current_base_sha:
            errors.append("pin_base_sha requested but base_sha missing in stamp or current checkout")
        elif expected_base != current_base_sha:
            errors.append(f"base_sha drifted from pinned stamp: stamp={expected_base}, current={current_base_sha}")

    return errors, notes
