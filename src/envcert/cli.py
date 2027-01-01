"""argparse CLI for envcert (stdlib only).

Exit-code contract:
  review:  0 = advisory results or skipped, 2 = setup/agent error
  demo:    0 = all expected demonstration outcomes reproduced; 1 = demo assertion failed
  recipes: 0 = ok; 2 = invalid recipe / unsafe target directory
  audit:   0 = verifier calibrated; 2 = not calibrated or invalid input (fail closed)
  stamp:   0 = stamp issued (level=verifier_calibrated); 2 = NOT_CERTIFIED (level recorded in JSON)
  verify:  0 = VERIFIED; 1 = REFUTED (checks violated); 2 = INCONCLUSIVE (stamp drift, containment, UNKNOWN, bad input)

Uncaught exceptions never leak exit code 1 on `verify`: main catches all Exceptions and returns 2.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import __version__
from .audit import run_audit, write_audit_reports
from .packs import init_recipe, list_builtin_recipes
from .stamp import make_stamp
from .util import read_json, write_json
from .verify import run_verify


def _print_audit_summary(doc: dict[str, Any]) -> None:
    s = doc["summary"]["tier1"]
    print(f"envcert audit: calibrated={doc['calibrated']}")
    print(
        f"  Tier-1 verifier (bad controls n={s['n_bad']}): kill_rate={s['kill_rate']} (killed {s['kills']}), "
        f"false_accepts={s['false_accepts']} (bad accepted by verifier), unknown_bad={s['unknown_bad']}"
    )
    print(
        f"  Tier-1 verifier (valid controls n={s['n_valid']}): false_rejects={s['false_rejects']} "
        f"(valid rejected), unknown_valid={s['unknown_valid']}, decisive_coverage={s['decisive_coverage']}"
    )
    paired = doc["summary"].get("paired_t1_t2")
    if paired:
        fa = paired["false_accept_given_t1_pass"]
        print(
            f"  Paired T1/T2: of {fa['denominator']} candidates accepted by Tier-1, {fa['numerator']} were refuted by Tier-2 "
            f"(false_accept_given_t1_pass = {fa['numerator']}/{fa['denominator']} = {fa['rate']}, Wilson95 {fa['wilson95']})"
        )
    for f in doc["calibration_failures"]:
        print(f"  failure: {f}")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="envcert", description="Find missing regression tests in Python PRs and calibrate security verifiers.")
    p.add_argument("--version", action="version", version=f"envcert {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser(
        "demo", help="Run offline self-checking demonstration (zero API keys)",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="Exit codes:\n  0  self-check reproduced all expected outcomes\n  1  at least one expected demo outcome did not occur\n  2  setup or CLI error",
    )
    d.add_argument("--out-dir", default="demo-output")
    d.add_argument("--json", action="store_true")

    r = sub.add_parser("recipes", help="List or initialize built-in mechanism recipe packs")
    rsub = r.add_subparsers(dest="recipe_cmd", required=True)
    rl = rsub.add_parser("list", help="List built-in recipes")
    rl.add_argument("--json", action="store_true")
    ri = rsub.add_parser("init", help="Write a starter pack directory")
    ri.add_argument("recipe_id")
    ri.add_argument("--out", required=True)
    ri.add_argument("--target-file", default=None)
    ri.add_argument("--function", default=None)
    ri.add_argument("--cmd", default=None, help="Override tier1_cmd in generated pack.json (your verifier command)")
    ri.add_argument("--force", action="store_true")

    a = sub.add_parser(
        "audit", help="Calibrate a verifier against negative and positive controls",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  verifier calibrated under policy (calibrated=true)\n"
            "  2  NOT calibrated (calibrated=false) or invalid input; never exits 1\n\n"
            "Verifier command exit mapping (--cmd, exit 0 must mean 'candidate accepted'):\n"
            "  exit 0                   -> HOLDS (verifier accepts candidate)\n"
            "  exit 1 (or pack violated_exit_codes) -> VIOLATED (verifier rejects candidate)\n"
            "  other exit codes (2, 126, 127...), timeout -> UNKNOWN (never counted as a kill)\n\n"
            "Metrics: false_accepts counts bad candidates accepted by Tier-1 (denominator n_bad). "
            "false_accept_given_t1_pass counts candidates accepted by Tier-1 AND refuted by Tier-2 heldout "
            "(denominator = all Tier-1 accepted candidates).\n"
            "Policy flags (--min-kill-rate, --min-coverage, --min-bad, --min-valid) only tighten pack policy."
        ),
    )
    a.add_argument("--pack", default=None, help="Pack directory containing pack.json")
    a.add_argument("--workspace", default=".", help="Workspace containing target file and verifier tests")
    a.add_argument("--target-file", "--file", dest="target_file", default=None)
    a.add_argument("--func", default=None)
    a.add_argument("--cmd", default=None, help="Verifier command to audit (exit 0 = candidate accepted)")
    a.add_argument("--reference-file", default=None, help="Reference implementation used to generate AST mutants")
    a.add_argument("--positives", nargs="*", default=None, help="Positive control files/dirs/globs")
    a.add_argument("--negatives", nargs="*", default=None, help="Negative control files/dirs/globs")
    a.add_argument("--heldout-cmd", default=None)
    a.add_argument("--max-mutants", type=int, default=30)
    a.add_argument("--timeout-s", type=float, default=15.0)
    a.add_argument("--seeds", default=None, help="Comma-separated integer seeds for heldout runs")
    a.add_argument("--jobs", type=int, default=1)
    a.add_argument("--runner", choices=["local", "docker"], default="local")
    a.add_argument("--image", default=None)
    a.add_argument("--require-network-isolation", action="store_true")
    # Policy overrides can only tighten pack policy, never weaken it:
    a.add_argument("--min-kill-rate", type=float, default=None)
    a.add_argument("--min-coverage", type=float, default=None)
    a.add_argument("--min-bad", type=int, default=None)
    a.add_argument("--min-valid", type=int, default=None)
    a.add_argument("--out", default="audit.json")
    a.add_argument("--sarif", default=None)
    a.add_argument("--markdown", default=None)

    s = sub.add_parser(
        "stamp", help="Issue a verifier_calibrated stamp from a passing audit",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  stamp issued (level='verifier_calibrated')\n"
            "  2  REFUSED (writes a NOT_CERTIFIED refusal record to --out; that file is NOT usable for verify)\n\n"
            "Notes: keep --out and --audit outside the pack directory (pack file hashes are bound into stamp).\n"
            "  --strict-containment / --require-containment refuses non-docker runners.\n"
            "  Set ENVCERT_SIGNING_KEY in env to attach HMAC-SHA256 (verify requires matching key)."
        ),
    )
    s.add_argument("--audit", required=True)
    s.add_argument("--pack", required=True)
    s.add_argument("--out", required=True)
    s.add_argument("--ttl-hours", type=int, default=720)
    s.add_argument("--runner", choices=["local", "docker"], default=None)
    s.add_argument("--image", default=None)
    s.add_argument("--image-digest", default=None)
    s.add_argument("--base-sha", default=None)
    s.add_argument("--pin-base-sha", action="store_true")
    s.add_argument("--require-containment", "--strict-containment", dest="require_containment", action="store_true")

    v = sub.add_parser(
        "verify", help="Verify candidate workspace or git patch against a stamped mechanism pack",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Exit codes:\n"
            "  0  VERIFIED (all required checks returned HOLDS under a valid stamp unless --advisory)\n"
            "  1  REFUTED (at least one required check VIOLATED, including frozen-path test edits)\n"
            "  2  INCONCLUSIVE (stamp invalid/expired/drifted, UNKNOWN check, containment unavailable, bad input)\n\n"
            "Notes:\n"
            "  --stamp required unless --advisory (advisory labels level=advisory_unstamped; never gate CI on it).\n"
            "  --cmd override in non-advisory mode must equal the stamped command hash or verification fails closed.\n"
            "  --strict-containment / --require-containment refuses runner=local before running any checks.\n"
            "  containment_assurance in JSON is 'container_networkless' only for Docker runner stamps, else 'unverified_local'."
        ),
    )
    v.add_argument("--pack", required=True)
    v.add_argument("--stamp", default=None)
    v.add_argument("--advisory", action="store_true", help="Pilot mode without stamp (never for required branch gates)")
    v.add_argument("--workspace", default=None, help="Candidate directory mode")
    v.add_argument("--base-workspace", default=None, help="Base checkout providing frozen test files (directory mode)")
    v.add_argument("--repo", default=None, help="Git repository path (git mode)")
    v.add_argument("--base", default=None, help="Base git revision")
    v.add_argument("--head", default=None, help="Head git revision, or WORKTREE for working tree")
    v.add_argument("--patch", default=None, help="Unified diff file to apply onto base")
    v.add_argument("--runner", choices=["local", "docker"], default=None)
    v.add_argument("--image", default=None)
    v.add_argument("--cmd", default=None, help="Override tier1 command (non-advisory: must match stamped command)")
    v.add_argument("--timeout-s", type=float, default=None)
    v.add_argument("--require-network-isolation", action="store_true")
    v.add_argument("--allow-preexisting-failures", action="store_true")
    v.add_argument("--pin-base-sha", action="store_true")
    v.add_argument("--require-hmac", action="store_true")
    v.add_argument("--require-containment", "--strict-containment", dest="require_containment", action="store_true")
    v.add_argument("--out", default="verdict.json")
    v.add_argument("--sarif", default=None)
    v.add_argument("--markdown", default=None)
    v.add_argument("--quiet", action="store_true")
    from .dashboard.server import add_parser as add_dashboard
    from .review.command import add_parser as add_review

    add_dashboard(sub)
    add_review(sub)
    return p


def _cmd_audit(args: argparse.Namespace) -> int:
    pack_dir = Path(args.pack).resolve() if args.pack else None
    target_file = args.target_file
    func_name = args.func
    cmd = args.cmd
    heldout_cmd = args.heldout_cmd
    image = args.image
    if pack_dir is not None:
        from .packs import load_pack

        cfg = load_pack(pack_dir)
        target_file = target_file or cfg["target_file"]
        func_name = func_name or cfg["function"]
        cmd = cmd or cfg["tier1_cmd"]
        image = image or cfg.get("image") or "python:3.12-slim"
    if not target_file or not func_name or not cmd:
        raise ValueError("audit requires target_file, func, and cmd (supply --pack or --file/--func/--cmd)")
    seeds = [int(s) for s in args.seeds.split(",") if s.strip()] if args.seeds else None
    policy_overrides = {
        "min_kill_rate": args.min_kill_rate,
        "min_decisive_coverage": args.min_coverage,
        "min_bad_controls": args.min_bad,
        "min_valid_controls": args.min_valid,
    }
    doc = run_audit(
        workspace=Path(args.workspace),
        target_file=target_file,
        func_name=func_name,
        cmd=cmd,
        pack_dir=pack_dir,
        reference_file=Path(args.reference_file) if args.reference_file else None,
        positive_paths=args.positives,
        negative_paths=args.negatives,
        heldout_cmd=heldout_cmd,
        policy_overrides=policy_overrides,
        max_mutants=args.max_mutants,
        timeout_s=args.timeout_s,
        seeds=seeds,
        jobs=max(1, args.jobs),
        runner=args.runner,
        image=image or "python:3.12-slim",
        require_network_isolation=args.require_network_isolation,
    )
    write_audit_reports(doc, Path(args.out), Path(args.sarif) if args.sarif else None, Path(args.markdown) if args.markdown else None)
    _print_audit_summary(doc)
    return 0 if doc["calibrated"] else 2


def _write_error_artifact(out_path: str | None, kind: str, exc: Exception, extra: dict[str, Any] | None = None) -> None:
    if not out_path:
        return
    try:
        doc: dict[str, Any] = {"tool": "envcert", "status": "INCONCLUSIVE", "error": f"{type(exc).__name__}: {exc}"}
        doc.update(extra or {})
        if kind == "verify":
            doc.update({
                "verdict": "INCONCLUSIVE", "exit_code": 2, "stage": "cli_error", "checks": [],
                "reasons": [f"{type(exc).__name__}: {exc}"], "stamp_verified": False,
            })
        else:
            doc["calibrated"] = False
        write_json(Path(out_path), doc)
    except Exception:
        pass


def _cmd_stamp(args: argparse.Namespace) -> int:
    audit_doc = read_json(Path(args.audit))
    doc, code = make_stamp(
        audit_doc, Path(args.pack), ttl_hours=args.ttl_hours, runner=args.runner,
        image=args.image, image_digest=args.image_digest, base_sha=args.base_sha,
        pin_base_sha=args.pin_base_sha, require_containment=args.require_containment,
    )
    write_json(Path(args.out), doc)
    if code != 0:
        print(f"envcert stamp: REFUSED (level=NOT_CERTIFIED) -> {args.out}", file=sys.stderr)
        print("  WARNING: the file written to --out is a REFUSAL RECORD ONLY, NOT a usable stamp for `envcert verify`.", file=sys.stderr)
        print(f"  reason: {doc.get('refusal_reason', '')}", file=sys.stderr)
    else:
        print(f"envcert stamp: level={doc['level']} out={args.out}")
    return code


def _cmd_verify(args: argparse.Namespace) -> int:
    try:
        doc, code = _run_verify_inner(args)
    except Exception as exc:
        _write_error_artifact(args.out, "verify", exc)
        print(f"envcert: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if not args.quiet:
        print(f"envcert verify: verdict={doc['verdict']} exit={code} stage={doc.get('stage', 'checks')} level={doc['verification_level']}")
        cont = doc.get("containment") or {}
        print(
            f"  containment: runner={cont.get('runner')} network_isolated={cont.get('network_isolated')} "
            f"containment_assurance={cont.get('containment_assurance')}"
        )
        for r in doc.get("reasons", [])[:5]:
            print(f"  reason: {r}")
        for n in doc.get("notes", [])[:3]:
            print(f"  note: {n}")
    return code


def _run_verify_inner(args: argparse.Namespace):
    return run_verify(
        pack_dir=Path(args.pack),
        stamp_path=Path(args.stamp) if args.stamp else None,
        workspace=Path(args.workspace) if args.workspace else None,
        base_workspace=Path(args.base_workspace) if args.base_workspace else None,
        repo=Path(args.repo) if args.repo else None,
        base=args.base, head=args.head,
        patch=Path(args.patch) if args.patch else None,
        runner=args.runner, image=args.image, cmd_override=args.cmd,
        require_network_isolation=args.require_network_isolation,
        allow_preexisting_failures=args.allow_preexisting_failures,
        timeout_s=args.timeout_s, advisory=args.advisory,
        pin_base_sha=args.pin_base_sha, require_hmac=args.require_hmac,
        require_containment=args.require_containment,
        out=Path(args.out) if args.out else None,
        sarif_path=Path(args.sarif) if args.sarif else None,
        markdown_path=Path(args.markdown) if args.markdown else None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "demo":
            from .demo import run_demo

            doc, code = run_demo(Path(args.out_dir))
            if args.json:
                print(json.dumps(doc, indent=2))
            else:
                print("envcert offline demo (zero model calls, zero API keys)\n")
                rows = doc["steps"]
                w1 = max([len("step")] + [len(r["name"]) for r in rows])
                w2 = max([len("expected")] + [len(r["expected"]) for r in rows])
                w3 = max([len("observed")] + [len(r["observed"]) for r in rows])
                print(f"{'step':<{w1}}  {'expected':<{w2}}  {'observed':<{w3}}  result")
                print("-" * (w1 + w2 + w3 + 16))
                for row in rows:
                    print(f"{row['name']:<{w1}}  {row['expected']:<{w2}}  {row['observed']:<{w3}}  {'PASS' if row['ok'] else 'FAIL'}")
                print(f"\nartifacts: {doc['out_dir']}")
                print(f"demo self-check: {'PASS' if code == 0 else 'FAIL'}")
            return code

        if args.command == "recipes":
            if args.recipe_cmd == "list":
                items = list_builtin_recipes()
                if args.json:
                    print(json.dumps(items, indent=2))
                else:
                    for it in items:
                        print(f"{it['id']:<20} {it['function']:<28} {it['title']}")
                return 0
            out = init_recipe(
                args.recipe_id, Path(args.out), target_file=args.target_file,
                function=args.function, tier1_cmd=args.cmd, force=args.force,
            )
            print(f"envcert recipes init: wrote starter pack at {out}")
            print(f"  next: envcert audit --pack {out} --workspace <workspace> --out audit.json")
            return 0

        if args.command == "dashboard":
            from .dashboard.server import serve
            return serve(args)
        if args.command == "review":
            from .review.command import command
            return command(args)
        if args.command == "audit":
            return _cmd_audit(args)
        if args.command == "stamp":
            return _cmd_stamp(args)
        if args.command == "verify":
            return _cmd_verify(args)
    except (FileNotFoundError, FileExistsError, ValueError) as exc:
        # Plain-language user error without raw exception class names; still exit 2 fail closed
        print(f"envcert: error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        # Fail closed with exit 2 (never exit 1, which `verify` reserves for REFUTED)
        print(f"envcert: error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 2
