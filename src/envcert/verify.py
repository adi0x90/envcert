"""Patch and workspace verification gate (`envcert verify`).

Exit codes (distinct from audit/stamp, which exit 0 or 2):
  0  VERIFIED       all required checks HOLDS, stamp valid (unless --advisory)
  1  REFUTED        at least one required check VIOLATED (patch refuted or test tamper)
  2  INCONCLUSIVE   stamp invalid/drifted, containment unavailable, or any required check UNKNOWN
                    (exit 2 never silently becomes a pass; drift is never reported as patch refutation)
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path
from typing import Any

from . import __version__
from .packs import file_map, load_pack
from .runner import RunnerConfig, run_verifier
from .sarif import verify_to_sarif
from .stamp import validate_stamp
from .stats import HOLDS, UNKNOWN, VIOLATED, combine_property_verdicts
from .util import copy_workspace, run_argv, sha256_bytes, sha256_obj, tree_sha256, utc_now_iso, write_json


def git_rev_parse(repo: Path, rev: str) -> str:
    res = run_argv(["git", "-C", str(repo), "rev-parse", rev], timeout_s=20)
    if res.returncode != 0:
        raise RuntimeError(f"git rev-parse {rev!r} failed: {res.stderr.strip()}")
    return res.stdout.strip()


def git_archive_to(repo: Path, rev: str, dest: Path) -> None:
    proc = subprocess.run(
        ["git", "-C", str(repo), "archive", "--format=tar", rev],
        capture_output=True, check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"git archive {rev!r} failed: {proc.stderr.decode('utf-8', errors='replace')[:400]}")
    dest.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tf:
        # Validate member paths before extraction regardless of Python minor version
        for m in tf.getmembers():
            p = Path(m.name)
            if p.is_absolute() or ".." in p.parts:
                raise RuntimeError(f"unsafe path in git archive: {m.name}")
            if m.islnk() or (m.issym() and (Path(m.linkname).is_absolute() or ".." in Path(m.linkname).parts)):
                raise RuntimeError(f"unsafe link target in git archive: {m.name} -> {m.linkname}")
        if "filter" in tarfile.TarFile.extractall.__code__.co_varnames:
            tf.extractall(dest, filter="data")
        else:
            tf.extractall(dest)


def _validate_patch_paths(text: str) -> None:
    for line in text.splitlines():
        candidates: list[str] = []
        if line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                candidates.extend([parts[2], parts[3]])
        elif line.startswith(("--- ", "+++ ")):
            tok = line[4:].split("\t")[0].split(" ")[0].strip()
            candidates.append(tok)
        for tok in candidates:
            if tok == "/dev/null":
                continue
            clean = tok
            if clean.startswith(("a/", "b/")):
                clean = clean[2:]
            p = Path(clean)
            if p.is_absolute() or ".." in p.parts or "\\" in clean:
                raise RuntimeError(f"patch contains unsafe path {tok!r}")


def apply_patch(tree_dir: Path, patch_path: Path) -> None:
    patch_path = Path(patch_path).resolve()
    text = patch_path.read_text(encoding="utf-8")
    _validate_patch_paths(text)
    # Apply via git apply (works on plain directory trees without git metadata)
    res = run_argv(["git", "apply", "--whitespace=nowarn", str(patch_path)], cwd=tree_dir, timeout_s=30)
    if res.returncode != 0:
        # Fallback to `patch -p1` if git apply unavailable/failed on context-free diffs
        if shutil.which("patch"):
            res2 = run_argv(["patch", "-p1", "--batch", "--forward", "-i", str(patch_path)], cwd=tree_dir, timeout_s=30)
            if res2.returncode == 0:
                return
        raise RuntimeError(f"patch {patch_path} failed to apply cleanly: {(res.stderr or res.stdout).strip()[:500]}")


def _verdict_md(doc: dict[str, Any]) -> str:
    lines = [
        "# envcert gate verdict",
        "",
        f"**Verdict: {doc['verdict']}** (exit code `{doc['exit_code']}`, level `{doc['verification_level']}`, stamp verified `{doc['stamp_verified']}`)",
        "",
        "| Check | Verdict | Detail |",
        "|---|---|---|",
    ]
    for c in doc.get("checks", []):
        detail = str(c.get("detail", "")).replace("|", "\\|").replace("\n", " ")[:220]
        lines.append(f"| `{c['name']}` | `{c['verdict']}` | {detail} |")
    if doc.get("reasons"):
        lines += ["", "## Reasons", ""] + [f"- {r}" for r in doc["reasons"]]
    cont = doc.get("containment") or {}
    lines += [
        "",
        f"Containment: runner=`{cont.get('runner')}`, network_isolated=`{cont.get('network_isolated')}`, "
        f"frozen tests restored from base=`{cont.get('frozen_tests_restored_from_base')}`, "
        f"frozen test files changed by candidate=`{doc.get('frozen_test_tampered')}`",
    ]
    return "\n".join(lines) + "\n"


def run_verify(
    pack_dir: Path,
    stamp_path: Path | None = None,
    workspace: Path | None = None,
    base_workspace: Path | None = None,
    repo: Path | None = None,
    base: str | None = None,
    head: str | None = None,
    patch: Path | None = None,
    runner: str | None = None,
    image: str | None = None,
    cmd_override: str | None = None,
    require_network_isolation: bool = False,
    allow_preexisting_failures: bool = False,
    timeout_s: float | None = None,
    advisory: bool = False,
    pin_base_sha: bool = False,
    require_hmac: bool = False,
    require_containment: bool = False,
    out: Path | None = None,
    sarif_path: Path | None = None,
    markdown_path: Path | None = None,
) -> tuple[dict[str, Any], int]:
    pack_dir = Path(pack_dir).resolve()
    reasons: list[str] = []
    notes: list[str] = []

    def finish(doc: dict[str, Any], code: int) -> tuple[dict[str, Any], int]:
        doc["exit_code"] = code
        if out is not None:
            write_json(out, doc)
        if sarif_path is not None:
            write_json(sarif_path, verify_to_sarif(doc))
        if markdown_path is not None:
            mp = Path(markdown_path)
            mp.parent.mkdir(parents=True, exist_ok=True)
            mp.write_text(_verdict_md(doc), encoding="utf-8")
        return doc, code

    def fail_closed(stage: str, errs: list[str]) -> tuple[dict[str, Any], int]:
        doc = {
            "verdict_version": "0.1",
            "tool_version": __version__,
            "created_at": utc_now_iso(),
            "verdict": "INCONCLUSIVE",
            "stage": stage,
            "verification_level": "none",
            "stamp_verified": False,
            "pack": None,
            "pack_sha256": None,
            "checks": [],
            "reasons": errs,
            "notes": notes,
            "containment": {
                "runner": runner or "local",
                "network_isolated": False,
                "containment_assurance": "none",
                "pack_outside_workspace": True,
                "frozen_tests_restored_from_base": False,
            },
            "frozen_test_tampered": False,
        }
        return finish(doc, 2)

    # 1. Load pack
    try:
        cfg = load_pack(pack_dir)
    except Exception as exc:
        return fail_closed("pack_load", [f"cannot load pack.json: {exc}"])

    # 2. Stamp validation before running any candidate or test code
    stamp_doc = None
    if not advisory:
        if stamp_path is None:
            return fail_closed("stamp_missing", ["--stamp is required unless --advisory pilot mode is explicitly selected"])
        try:
            from .util import read_json

            stamp_doc = read_json(stamp_path)
        except Exception as exc:
            return fail_closed("stamp_load", [f"cannot read stamp file: {exc}"])

    eff_runner = runner or (stamp_doc.get("runner") if stamp_doc and not runner else None) or "local"
    eff_image = image or (stamp_doc.get("image") if stamp_doc else None) or cfg.get("image", "python:3.12-slim")

    if stamp_doc is not None:
        errors, s_notes = validate_stamp(
            stamp_doc, pack_dir, eff_runner, eff_image,
            pin_base_sha=pin_base_sha, current_base_sha=None, require_hmac=require_hmac,
        )
        notes.extend(s_notes)
        if errors:
            return fail_closed("stamp_validation", errors)

    tier1_cmd = cmd_override if cmd_override is not None else (stamp_doc["verifier"]["cmd"] if stamp_doc else cfg.get("tier1_cmd"))
    heldout_cmd = (stamp_doc["verifier"]["heldout_cmd"] if stamp_doc else cfg.get("heldout_cmd"))
    timeout_eff = float(timeout_s) if timeout_s else float(stamp_doc["verifier"]["timeout_s"] if stamp_doc else 20.0)

    if stamp_doc is not None:
        stamped_v = stamp_doc.get("verifier") or {}
        if tier1_cmd and sha256_obj(tier1_cmd) != stamped_v.get("cmd_sha256"):
            return fail_closed("stamp_validation", ["tier1_cmd override differs from the verifier command certified in stamp"])
        if not heldout_cmd:
            return fail_closed("stamp_validation", ["stamp verification requires pack heldout_cmd for mechanism checks"])

    if eff_runner not in ("local", "docker"):
        return fail_closed("runner", [f"invalid runner {eff_runner!r}"])
    if require_containment and eff_runner != "docker":
        return fail_closed("containment_required", ["strict containment requested (--require-containment) but runner is not docker; refusing unisolated local execution"])

    # 3. Materialize candidate and base trees in temp dir (never modify caller directories)
    tmp_root = Path(tempfile.mkdtemp(prefix="envcert-verify-"))
    try:
        base_tree: Path | None = None
        cand_tree: Path
        base_sha_val = None
        head_sha_val = None

        if repo is not None:
            repo = Path(repo).resolve()
            if not base:
                return fail_closed("materialize", ["--base <git-rev> is required with --repo"])
            try:
                base_sha_val = git_rev_parse(repo, base)
                base_tree = tmp_root / "base_raw"
                git_archive_to(repo, base, base_tree)
                cand_tree = tmp_root / "cand_raw"
                if patch is not None:
                    git_archive_to(repo, base, cand_tree)
                    apply_patch(cand_tree, patch)
                    head_sha_val = "patched:" + sha256_bytes(Path(patch).read_bytes())[:12]
                elif head and head != "WORKTREE":
                    head_sha_val = git_rev_parse(repo, head)
                    git_archive_to(repo, head, cand_tree)
                else:
                    copy_workspace(repo, cand_tree)
                    head_sha_val = "WORKTREE"
            except Exception as exc:
                return fail_closed("materialize", [str(exc)])

            if stamp_doc is not None and (pin_base_sha or stamp_doc.get("pin_base_sha")):
                expected = stamp_doc.get("base_sha")
                if expected and expected != base_sha_val:
                    return fail_closed("stamp_validation", [f"base_sha drifted from pinned stamp: stamp={expected}, current={base_sha_val}"])
        elif workspace is not None:
            workspace = Path(workspace).resolve()
            if not workspace.is_dir():
                return fail_closed("materialize", [f"--workspace not found: {workspace}"])
            cand_tree = tmp_root / "cand_raw"
            copy_workspace(workspace, cand_tree)
            if patch is not None:
                try:
                    apply_patch(cand_tree, patch)
                except Exception as exc:
                    return fail_closed("materialize", [str(exc)])
            if base_workspace is not None:
                bw = Path(base_workspace).resolve()
                if not bw.is_dir():
                    return fail_closed("materialize", [f"--base-workspace not found: {bw}"])
                base_tree = tmp_root / "base_raw"
                copy_workspace(bw, base_tree)
        else:
            return fail_closed("materialize", ["supply --workspace (directory mode) or --repo with --base (git mode)"])

        # Stamp drift checks that depend on materialized base
        if stamp_doc is not None and (pin_base_sha or stamp_doc.get("pin_base_sha")):
            # If no git base available and pin required, fail closed
            if not base_sha_val:
                return fail_closed("stamp_validation", ["pin_base_sha requires git mode (--repo --base) to resolve current base_sha"])

        # 4. Frozen path integrity check + staging from base
        frozen_paths = cfg.get("frozen_paths") or ["tests"]
        frozen_tampered = False
        tamper_details: list[str] = []
        restored_frozen = False

        cand_stage = tmp_root / "cand_stage"
        copy_workspace(cand_tree, cand_stage)

        if base_tree is not None:
            for rel in frozen_paths:
                base_sub = base_tree / rel
                cand_sub = cand_tree / rel
                base_files = file_map(base_sub) if base_sub.is_dir() else ({"__file__": sha256_obj(base_sub.read_bytes().hex())} if base_sub.is_file() else {})
                cand_files = file_map(cand_sub) if cand_sub.is_dir() else ({"__file__": sha256_obj(cand_sub.read_bytes().hex())} if cand_sub.is_file() else {})
                if base_files != cand_files:
                    for k in sorted(set(base_files) | set(cand_files)):
                        label = rel if k == "__file__" else (Path(rel) / k).as_posix()
                        if k not in cand_files:
                            tamper_details.append(f"deleted {label}")
                        elif k not in base_files:
                            tamper_details.append(f"added {label}")
                        elif base_files[k] != cand_files[k]:
                            tamper_details.append(f"modified {label}")
                dst_sub = cand_stage / rel
                if base_sub.is_dir():
                    if dst_sub.exists():
                        shutil.rmtree(dst_sub)
                    shutil.copytree(base_sub, dst_sub)
                    restored_frozen = True
                elif base_sub.is_file():
                    if dst_sub.is_dir():
                        shutil.rmtree(dst_sub)
                    dst_sub.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(base_sub, dst_sub)
                    restored_frozen = True
                elif dst_sub.exists():
                    if dst_sub.is_dir():
                        shutil.rmtree(dst_sub)
                    else:
                        dst_sub.unlink()
        if tamper_details:
            frozen_tampered = True

        checks: list[dict[str, Any]] = []
        vec = tuple(stamp_doc["verifier"].get("violated_exit_codes", [1]) if stamp_doc else cfg.get("violated_exit_codes", [1]))
        runner_cfg = RunnerConfig(
            runner=eff_runner, image=eff_image, timeout_s=timeout_eff, pack_dir=pack_dir,
            target_file=cfg["target_file"], func_name=cfg["function"],
            require_network_isolation=require_network_isolation,
            violated_exit_codes=vec,
        )
        network_isolated_seen = False

        # 4a. Frozen test integrity check
        if frozen_tampered:
            checks.append({
                "name": "frozen_path_integrity",
                "verdict": VIOLATED,
                "detail": f"candidate modified base-protected paths ({len(tamper_details)} changes): " + "; ".join(tamper_details[:5]) + ". Frozen base copies were restored for test runs.",
            })
        else:
            checks.append({
                "name": "frozen_path_integrity",
                "verdict": HOLDS,
                "detail": "candidate left base-protected paths unchanged" if base_tree is not None else "no base tree supplied for frozen-path comparison",
            })

        # 4b. Tier-1 verifier command (on candidate with restored frozen paths, plus base baseline)
        tier1_preexisting_note = None
        if tier1_cmd:
            t1_res = run_verifier(tier1_cmd, cand_stage, runner_cfg)
            network_isolated_seen = network_isolated_seen or bool(t1_res.get("network_isolated"))
            t1_verdict = t1_res["verdict"]
            t1_detail = f"exit={t1_res['returncode']}, duration={t1_res['duration_s']}s"
            if t1_res["error_kind"] == "containment_unavailable":
                t1_verdict = UNKNOWN
                t1_detail = t1_res["stderr"]
            elif t1_verdict == VIOLATED and base_tree is not None:
                base_res = run_verifier(tier1_cmd, base_tree, runner_cfg)
                if base_res["verdict"] == VIOLATED:
                    if allow_preexisting_failures:
                        t1_verdict = HOLDS
                        tier1_preexisting_note = "base tree also fails tier1_cmd (pre-existing failures); accepted via explicit --allow-preexisting-failures opt-in"
                        t1_detail += " | " + tier1_preexisting_note
                    else:
                        t1_verdict = UNKNOWN
                        t1_detail = "both base and candidate fail tier1_cmd; cannot distinguish pre-existing failures from new regressions without test-identity diff (default fail-closed INCONCLUSIVE; pass --allow-preexisting-failures to opt in)"
            checks.append({
                "name": "tier1_verifier",
                "verdict": t1_verdict,
                "detail": t1_detail,
                "exit_code": t1_res["returncode"],
                "stdout_tail": (t1_res["stdout"] or "")[-1200:],
                "stderr_tail": (t1_res["stderr"] or "")[-1200:],
            })

        # 4c. Held-out mechanism pack check across seeds (pack never placed inside workspace)
        if heldout_cmd:
            seeds = stamp_doc["verifier"]["seeds"] if stamp_doc and stamp_doc.get("verifier", {}).get("seeds") else cfg.get("seeds") or [20261231]
            per_seed: list[dict[str, Any]] = []
            for s in seeds:
                cfg_s = RunnerConfig(
                    runner=runner_cfg.runner, image=runner_cfg.image, timeout_s=runner_cfg.timeout_s,
                    pack_dir=runner_cfg.pack_dir, target_file=runner_cfg.target_file, func_name=runner_cfg.func_name,
                    require_network_isolation=runner_cfg.require_network_isolation,
                    extra_env={"ENVCERT_SEED": str(s)},
                    violated_exit_codes=runner_cfg.violated_exit_codes,
                )
                r = run_verifier(heldout_cmd, cand_stage, cfg_s, cwd_outside=True, host_grader=True)
                network_isolated_seen = network_isolated_seen or bool(r.get("network_isolated"))
                per_seed.append({"seed": s, **r})
                # Universal property semantics: one refuting seed already refutes the candidate.
                # Stop early to avoid paying timeout costs on remaining seeds for an already-refuted patch.
                if r["verdict"] == VIOLATED:
                    break
            hv = combine_property_verdicts([x["verdict"] for x in per_seed])
            failing_seeds = [x for x in per_seed if x["verdict"] != HOLDS]
            detail = f"{len(per_seed)} seed(s) evaluated; verdict={hv}"
            if failing_seeds:
                f0 = failing_seeds[0]
                detail += f" | seed {f0['seed']} {f0['verdict']}: {((f0['stderr'] or f0['stdout']) or '').strip()[:400]}"
            checks.append({
                "name": "heldout_mechanism",
                "verdict": hv,
                "detail": detail,
                "seeds": [
                    {"seed": x["seed"], "verdict": x["verdict"], "exit_code": x["returncode"], "duration_s": x["duration_s"], "stdout_tail": (x["stdout"] or "")[-600:], "stderr_tail": (x["stderr"] or "")[-600:]}
                    for x in per_seed
                ],
            })

        # 5. Aggregate 3-valued verdict
        verdicts = [c["verdict"] for c in checks]
        if VIOLATED in verdicts:
            overall = "REFUTED"
            code = 1
            for c in checks:
                if c["verdict"] == VIOLATED:
                    reasons.append(f"{c['name']}: {c['detail']}")
        elif UNKNOWN in verdicts:
            overall = "INCONCLUSIVE"
            code = 2
            for c in checks:
                if c["verdict"] == UNKNOWN:
                    reasons.append(f"{c['name']} unmeasured (UNKNOWN): {c['detail']}")
        else:
            overall = "VERIFIED"
            code = 0
            reasons.append("all required checks returned HOLDS under verified pack and containment settings")

        level = "verified_mechanism"
        if advisory:
            level = "advisory_unstamped"
            notes.append("advisory mode: stamp policy and pack drift checks were NOT enforced; do not use for required branch checks")
        elif not heldout_cmd:
            level = "verified_tier1_only"

        doc = {
            "verdict_version": "0.1",
            "tool_version": __version__,
            "created_at": utc_now_iso(),
            "verdict": overall,
            "verification_level": level,
            "stamp_verified": stamp_doc is not None and not advisory,
            "advisory": bool(advisory),
            "pack": cfg["name"],
            "pack_sha256": stamp_doc.get("pack_sha256") if stamp_doc else None,
            "candidate": {
                "source_tree_sha256": tree_sha256(cand_tree),
                "base_sha": base_sha_val,
                "head_sha": head_sha_val,
                "patch_sha256": sha256_bytes(Path(patch).read_bytes()) if patch else None,
            },
            "containment": {
                "runner": eff_runner,
                "network_isolated": network_isolated_seen if eff_runner == "docker" else False,
                "containment_assurance": (stamp_doc.get("containment_assurance") if stamp_doc and not advisory else "advisory_or_unstamped"),
                "pack_outside_workspace": True,
                "frozen_tests_restored_from_base": restored_frozen,
            },
            "frozen_test_tampered": frozen_tampered,
            "preexisting_failures_accepted": bool(tier1_preexisting_note),
            "checks": checks,
            "reasons": reasons,
            "notes": notes,
        }
        return finish(doc, code)
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)
