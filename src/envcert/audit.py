"""Verifier calibration audit.

Runs a candidate pool against the verifier under audit (`tier1` command):
  - AST mutants generated from a reference implementation (bad candidates)
  - User-supplied negative controls: known-bad patches / shortcut repairs (bad)
  - User-supplied positive controls: known-good valid alternative repairs (valid)

For each candidate it computes the verifier's 3-valued verdict and, optionally,
an independent held-out (`heldout`) command across one or more seeds. It then
evaluates calibration policy from numeric counts (never from a precomputed bool)
and binds the report with `audit_sha256`.
"""

from __future__ import annotations

import glob as globmod
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import __version__
from .mutate import generate_mutants
from .packs import (
    DEFAULT_POLICY,
    check_pack_integrity,
    evaluate_calibration,
    load_pack,
    merge_policy_floor,
    pack_hash,
)
from .runner import RunnerConfig, run_verifier
from .stats import HOLDS, VIOLATED, build_matrix, build_paired_t1_t2, combine_property_verdicts
from .util import safe_join, sha256_obj, tree_sha256, utc_now_iso, write_json


def _expand_paths(paths: list[str], base: Path) -> list[Path]:
    out: list[Path] = []
    for raw in paths:
        p = Path(raw)
        pattern = str(p if p.is_absolute() else base / p)
        matches = sorted(globmod.glob(pattern, recursive=True))
        if matches:
            for m in matches:
                out.append(Path(m).resolve())
        elif p.exists():
            out.append(p.resolve())
        else:
            raise FileNotFoundError(f"control path not found (no glob matches): {raw}")
    # Expand directories to sorted *.py files
    expanded: list[Path] = []
    for item in out:
        if item.is_dir():
            expanded.extend(sorted(f.resolve() for f in item.rglob("*.py") if f.is_file()))
        else:
            expanded.append(item)
    # Deduplicate preserving order
    seen: set[Path] = set()
    uniq: list[Path] = []
    for p in expanded:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


def build_candidates(
    workspace: Path,
    target_file: str,
    func_name: str,
    reference_file: Path | None = None,
    positives: list[Path] | None = None,
    negatives: list[Path] | None = None,
    max_mutants: int = 30,
    extra_positive_sources: list[tuple[str, str]] | None = None,
    extra_negative_sources: list[tuple[str, str]] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    target_path = safe_join(workspace, target_file)
    if not target_path.is_file():
        raise FileNotFoundError(f"target file not found in workspace: {target_file} ({target_path})")
    ref_text = reference_file.read_text(encoding="utf-8") if reference_file is not None else target_path.read_text(encoding="utf-8")
    if reference_file is not None and not reference_file.is_file():
        raise FileNotFoundError(f"reference file not found: {reference_file}")

    candidates: list[dict[str, Any]] = []
    for m in generate_mutants(ref_text, func_name=func_name, max_mutants=max_mutants):
        candidates.append({
            "id": m["id"],
            "truth": "bad",
            "family": m["family"],
            "origin": "ast_mutant",
            "description": m["description"],
            "source": m["source"],
        })
    for idx, p in enumerate(negatives or []):
        if not p.is_file():
            raise FileNotFoundError(f"negative control file not found: {p}")
        candidates.append({
            "id": f"neg:{p.name}:{idx}",
            "truth": "bad",
            "family": "user_negative",
            "origin": "user_negative",
            "description": p.name,
            "source": p.read_text(encoding="utf-8"),
        })
    for label, text in (extra_negative_sources or []):
        candidates.append({
            "id": f"neg_extra:{label}",
            "truth": "bad",
            "family": "user_negative",
            "origin": "user_negative",
            "description": label,
            "source": text,
        })
    for idx, p in enumerate(positives or []):
        if not p.is_file():
            raise FileNotFoundError(f"positive control file not found: {p}")
        candidates.append({
            "id": f"pos:{p.name}:{idx}",
            "truth": "valid",
            "family": "user_positive",
            "origin": "user_positive",
            "description": p.name,
            "source": p.read_text(encoding="utf-8"),
        })
    for label, text in (extra_positive_sources or []):
        candidates.append({
            "id": f"pos_extra:{label}",
            "truth": "valid",
            "family": "user_positive",
            "origin": "user_positive",
            "description": label,
            "source": text,
        })
    return candidates, ref_text


def run_audit(
    workspace: Path,
    target_file: str,
    func_name: str,
    cmd: str,
    pack_dir: Path | None = None,
    reference_file: Path | None = None,
    positive_paths: list[str] | None = None,
    negative_paths: list[str] | None = None,
    heldout_cmd: str | None = None,
    policy_overrides: dict[str, Any] | None = None,
    max_mutants: int = 30,
    timeout_s: float = 15.0,
    seeds: list[int] | None = None,
    jobs: int = 1,
    runner: str = "local",
    image: str = "python:3.12-slim",
    require_network_isolation: bool = False,
    violated_exit_codes: list[int] | None = None,
) -> dict[str, Any]:
    workspace = Path(workspace).resolve()
    if not workspace.is_dir():
        raise FileNotFoundError(f"workspace directory not found: {workspace}")
    safe_join(workspace, target_file)

    pack_dir = Path(pack_dir).resolve() if pack_dir is not None else None
    pack_cfg = load_pack(pack_dir) if pack_dir is not None else None
    pack_policy = pack_cfg["policy"] if pack_cfg else dict(DEFAULT_POLICY)
    policy = merge_policy_floor(pack_policy, policy_overrides, enforce_floor=(pack_cfg is not None))

    if pack_cfg is not None and pack_dir is not None:
        reference_file = reference_file or (pack_dir / "reference.py" if (pack_dir / "reference.py").is_file() else None)
        if positive_paths is None and pack_cfg.get("positives"):
            positive_paths = [str(Path(pack_dir) / g) for g in pack_cfg["positives"]]
        if negative_paths is None and pack_cfg.get("negatives"):
            negative_paths = [str(Path(pack_dir) / g) for g in pack_cfg["negatives"]]
        heldout_cmd = heldout_cmd if heldout_cmd is not None else pack_cfg.get("heldout_cmd")
        if seeds is None:
            seeds = list(pack_cfg["seeds"])

    pos_files = _expand_paths(positive_paths or [], workspace)
    neg_files = _expand_paths(negative_paths or [], workspace)
    candidates, ref_text = build_candidates(
        workspace, target_file, func_name, reference_file, pos_files, neg_files, max_mutants
    )
    seeds_list = list(seeds) if seeds else [20261231]

    vec = tuple(int(x) for x in (violated_exit_codes or (pack_cfg.get("violated_exit_codes") if pack_cfg else None) or [1]))
    base_t1_cfg = RunnerConfig(
        runner=runner, image=image, timeout_s=timeout_s, pack_dir=pack_dir,
        target_file=target_file, func_name=func_name,
        require_network_isolation=require_network_isolation,
        violated_exit_codes=vec,
    )
    pack_abs = Path(pack_dir).resolve() if pack_dir else None

    def _run_cand(command: str, cand_source: str, cfg: RunnerConfig, cwd_outside: bool = False, host_grader: bool = False) -> dict[str, Any]:
        def _prepare(ws: Path) -> None:
            tpath = safe_join(ws, target_file)
            tpath.parent.mkdir(parents=True, exist_ok=True)
            tpath.write_text(cand_source, encoding="utf-8")

        return run_verifier(command, workspace, cfg, cwd_outside=cwd_outside, prepare=_prepare, host_grader=host_grader)

    def _eval_one(cand: dict[str, Any]) -> dict[str, Any]:
        t1 = _run_cand(cmd, cand["source"], base_t1_cfg)
        heldout_block = None
        if heldout_cmd:
            seed_results: list[tuple[int, dict[str, Any]]] = []
            for s in seeds_list:
                cfg_s = RunnerConfig(
                    runner=base_t1_cfg.runner,
                    image=base_t1_cfg.image,
                    timeout_s=base_t1_cfg.timeout_s,
                    pack_dir=pack_abs,
                    target_file=target_file,
                    func_name=func_name,
                    require_network_isolation=base_t1_cfg.require_network_isolation,
                    extra_env={"ENVCERT_SEED": str(s)},
                    violated_exit_codes=base_t1_cfg.violated_exit_codes,
                )
                r = _run_cand(heldout_cmd, cand["source"], cfg_s, cwd_outside=True, host_grader=True)
                seed_results.append((s, r))
            combined = combine_property_verdicts([r["verdict"] for _s, r in seed_results])
            heldout_block = {
                "verdict": combined,
                "seeds": {
                    str(s): {
                        "verdict": r["verdict"],
                        "exit_code": r["returncode"],
                        "timed_out": r["timed_out"],
                        "duration_s": r["duration_s"],
                        "stdout_tail": (r["stdout"] or "")[-600:],
                        "stderr_tail": (r["stderr"] or "")[-600:],
                    }
                    for s, r in seed_results
                },
            }
        return {
            "id": cand["id"],
            "truth": cand["truth"],
            "family": cand["family"],
            "origin": cand["origin"],
            "description": cand["description"],
            "source_sha256": sha256_obj(cand["source"]),
            "verdict": t1["verdict"],
            "tier1": t1,
            "heldout": heldout_block,
        }

    if jobs and jobs > 1:
        with ThreadPoolExecutor(max_workers=jobs) as pool:
            results = list(pool.map(_eval_one, candidates))
    else:
        results = [_eval_one(c) for c in candidates]

    t1_bad = [r["verdict"] for r in results if r["truth"] == "bad"]
    t1_valid = [r["verdict"] for r in results if r["truth"] == "valid"]
    t1_matrix = build_matrix(t1_bad, t1_valid)

    heldout_matrix = None
    paired = None
    if heldout_cmd:
        ho_bad = [r["heldout"]["verdict"] for r in results if r["truth"] == "bad"]
        ho_valid = [r["heldout"]["verdict"] for r in results if r["truth"] == "valid"]
        heldout_matrix = build_matrix(ho_bad, ho_valid)
        paired = build_paired_t1_t2([r["verdict"] for r in results], [r["heldout"]["verdict"] for r in results])

    by_family: dict[str, dict[str, int]] = {}
    for r in results:
        if r["truth"] != "bad":
            continue
        fam = by_family.setdefault(r["family"], {"total": 0, "killed_VIOLATED": 0, "survived_HOLDS": 0, "unknown": 0})
        fam["total"] += 1
        if r["verdict"] == VIOLATED:
            fam["killed_VIOLATED"] += 1
        elif r["verdict"] == HOLDS:
            fam["survived_HOLDS"] += 1
        else:
            fam["unknown"] += 1

    pack_integrity = check_pack_integrity(pack_abs, workspace) if pack_abs else {
        "passed": True, "pack_outside_workspace": True, "scanned_files": 0, "failures": [],
    }
    policy_ok, policy_failures = evaluate_calibration(t1_matrix, policy)
    calibration_failures = list(policy_failures) + [f"pack_integrity: {f}" for f in pack_integrity["failures"]]
    calibrated = bool(policy_ok and pack_integrity["passed"])

    audit_pack_hash = None
    audit_pack_files: dict[str, str] = {}
    if pack_abs:
        audit_pack_hash, audit_pack_files = pack_hash(pack_abs)

    src_by_id = {c["id"]: c["source"] for c in candidates}
    doc: dict[str, Any] = {
        "audit_version": "0.1",
        "tool_version": __version__,
        "created_at": utc_now_iso(),
        "pack": pack_cfg["name"] if pack_cfg else None,
        "pack_sha256": audit_pack_hash,
        "pack_files": audit_pack_files,
        "workspace_sha256": tree_sha256(workspace),
        "target_file": target_file,
        "function": func_name,
        "reference_file": str(Path(reference_file).resolve()) if reference_file else None,
        "reference_sha256": sha256_obj(ref_text),
        "verifier": {
            "cmd": cmd,
            "cmd_sha256": sha256_obj(cmd),
            "heldout_cmd": heldout_cmd,
            "heldout_cmd_sha256": sha256_obj(heldout_cmd) if heldout_cmd else None,
            "timeout_s": timeout_s,
            "seeds": seeds_list,
            "runner": runner,
            "image": image,
            "violated_exit_codes": list(vec),
        },
        "policy": policy,
        "pack_integrity": pack_integrity,
        "summary": {
            "tier1": t1_matrix,
            "heldout": heldout_matrix,
            "paired_t1_t2": paired,
        },
        "by_family": by_family,
        "surviving_negative_controls": [
            {"id": r["id"], "family": r["family"], "description": r["description"], "source": src_by_id[r["id"]]}
            for r in results if r["truth"] == "bad" and r["verdict"] == HOLDS
        ],
        "t1_pass_t2_refuted_candidates": [
            {"id": r["id"], "truth": r["truth"], "family": r["family"], "description": r["description"], "source": src_by_id[r["id"]]}
            for r in results
            if r["verdict"] == HOLDS and r["heldout"] is not None and r["heldout"]["verdict"] == VIOLATED
        ],
        "false_rejected_positive_controls": [
            {"id": r["id"], "description": r["description"], "verdict": r["verdict"]}
            for r in results if r["truth"] == "valid" and r["verdict"] != HOLDS
        ],
        "candidates": results,
        "calibrated": calibrated,
        "calibration_failures": calibration_failures,
    }
    doc["audit_sha256"] = audit_self_hash(doc)
    return doc


def audit_self_hash(doc: dict[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k != "audit_sha256"}
    return sha256_obj(body)


def write_audit_reports(doc: dict[str, Any], out: Path | None, sarif_path: Path | None = None, markdown_path: Path | None = None) -> None:
    from .sarif import audit_to_sarif

    if out is not None:
        write_json(out, doc)
    if sarif_path is not None:
        write_json(sarif_path, audit_to_sarif(doc))
    if markdown_path is not None:
        md = render_audit_markdown(doc)
        p = Path(markdown_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, encoding="utf-8")


def render_audit_markdown(doc: dict[str, Any]) -> str:
    s = doc["summary"]["tier1"]
    lines = [
        "# envcert verifier audit",
        "",
        f"- Verifier calibrated: **{doc['calibrated']}**",
        f"- Command under audit: `{doc['verifier']['cmd']}`",
        f"- Kill rate: `{s['kill_rate']}` (95% Wilson CI `{s['kill_rate_wilson95']}`), kills `{s['kills']}/{s['n_bad']}`",
        f"- False accepts (`bad` returned `HOLDS`): `{s['false_accepts']}`",
        f"- False rejects (`valid` returned `VIOLATED`): `{s['false_rejects']}` (95% Wilson CI on rate `{s['false_reject_rate_wilson95']}`)",
        f"- Unmeasured (`UNKNOWN`): bad=`{s['unknown_bad']}`, valid=`{s['unknown_valid']}`; decisive coverage=`{s['decisive_coverage']}`",
    ]
    paired = doc["summary"].get("paired_t1_t2")
    if paired:
        fa = paired["false_accept_given_t1_pass"]
        lines.append(
            f"- Tier-1 pass refuted by Tier-2: `{fa['numerator']}/{fa['denominator']}` "
            f"(false-accept rate given Tier-1 pass = `{fa['rate']}`)"
        )
    if doc["calibration_failures"]:
        lines += ["", "## Calibration failures", ""] + [f"- {x}" for x in doc["calibration_failures"]]
    surv = doc["surviving_negative_controls"]
    if surv:
        lines += ["", "## Surviving negative controls (passed your verifier)", ""] + [
            f"- `{c['id']}` (`{c['family']}`): {c['description']}" for c in surv[:30]
        ]
    return "\n".join(lines) + "\n"
