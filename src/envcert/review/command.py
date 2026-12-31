"""CLI boundary for advisory review and report generation."""
import argparse
import json
import os
from pathlib import Path
import sys

from ..review_report import render_html, render_summary
from ..util import read_json, utc_now_iso
from .sandbox import IMAGE


def add_parser(sub):
    p = sub.add_parser("review", help="Review PR tests in Docker without a stamp or a required pack")
    p.add_argument("--metadata", type=Path, required=True, help="Normalized PR JSON, including full base and head IDs")
    p.add_argument("--repo", type=Path, default=Path("."), help="Git object store containing both commits")
    p.add_argument("--out-dir", type=Path, default=Path("review-output"))
    p.add_argument("--labels", default=os.environ.get("ENVCERT_LABELS", "envcert"))
    p.add_argument("--min-lines", type=int, default=os.environ.get("ENVCERT_MIN_LINES", "0"),
                   help="Select at or above this many PR additions plus deletions (0 disables)")
    p.add_argument("--max-mutants", type=int, choices=range(1, 11), default=6, help="Per changed function")
    p.add_argument("--image", default=IMAGE, help="Trusted pre-pulled Python image")
    p.add_argument("--pack", action="append", type=Path, default=[], help="Trusted contract directory (repeatable)")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--context-out", type=Path, help="Write bounded generation context outside report artifacts")
    mode.add_argument("--proposals", type=Path, help="Replay output of python -m envcert.review.omp")


def command(args: argparse.Namespace) -> int:
    from .engine import review
    from .omp import sensitive

    if args.context_out:
        if args.context_out.resolve().is_relative_to(args.out_dir.resolve()):
            raise ValueError("Keep generation context outside the uploaded report directory.")
        args.context_out.unlink(missing_ok=True)
    pr = read_json(args.metadata)
    try:
        result, context = review(pr, args.repo, labels=args.labels, min_lines=args.min_lines,
                                 image=args.image, limit=args.max_mutants, packs=args.pack,
                                 proposals=args.proposals)
        if args.context_out and context:
            raw = json.dumps(context, ensure_ascii=True)
            if sensitive(raw):
                note = "Possible credentials in the generation context. OMP skipped."
                result["agent"] = dict(status="skipped", detail=note)
                result["gaps"].append(note)
            elif len(raw) <= 75000:
                args.context_out.write_text(raw, encoding="ascii")
                result["agent"] = dict(status="pending", detail="Context prepared. See the replay report for any proposed tests.")
            else:
                result["gaps"].append("Context exceeds 75 KB. Generation skipped.")
    except Exception as exc:
        result = dict(schema=1, number=pr.get("number"), title=pr.get("title"), status="incomplete",
                      gaps=[f"Unable to complete review: {type(exc).__name__}: {str(exc)[:300]}"])
    # The Actions event SHA may name the default branch. Preserve the measured
    # commits and the PR identity separately from the workflow execution.
    for key in ("repository", "run_id", "run_attempt", "base", "head"):
        if key in pr:
            result[key] = pr[key]
    result.update(created_at=utc_now_iso(), stage="replay" if args.proposals else "measure")
    args.out_dir.mkdir(exist_ok=True, parents=True)
    for name, data in (("review.json", json.dumps(result, indent=2, ensure_ascii=True) + "\n"),
                       ("summary.md", render_summary(result)), ("review.html", render_html(result))):
        (args.out_dir / name).write_text(data, encoding="utf-8")
    print(f"EnvCert advisory review: {result['status']}. See review.html and review.json.")
    if result.get("agent", {}).get("status") == "error":
        print("Test generation unavailable. See review summary for details.", file=sys.stderr)
        return 2
    return 2 if "tests" not in result or any(t["name"] == "Test runner" for t in result["tests"]) else 0
