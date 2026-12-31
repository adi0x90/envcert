"""Pack loading, pack hashing, calibration policy evaluation, and built-in recipes."""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import Any

from .util import read_json, sha256_file, sha256_obj, write_json

RECIPES_ROOT = Path(__file__).resolve().parent / "recipes"
PACK_FILENAME = "pack.json"

DEFAULT_POLICY: dict[str, Any] = {
    "min_kill_rate": 0.90,
    "min_decisive_coverage": 0.95,
    "min_bad_controls": 5,
    "min_valid_controls": 2,
    "max_false_rejects": 0,
    "max_unknown_positive": 0,
}

DEFAULT_SEEDS = [20261231]
HOST_PATH_MARKERS = ("/Users/", "C:\\Users\\")
CONFLICT_MARKERS = ("<<<<<<<", ">>>>>>>")


def list_builtin_recipes() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not RECIPES_ROOT.is_dir():
        return out
    for child in sorted(RECIPES_ROOT.iterdir()):
        spec_path = child / "recipe.json"
        if child.is_dir() and spec_path.is_file():
            spec = read_json(spec_path)
            out.append({
                "id": spec["id"],
                "title": spec["title"],
                "function": spec["function"],
                "target_file": spec["target_file"],
                "contract": spec["contract"],
            })
    return out


def get_recipe_dir(recipe_id: str) -> Path:
    """Resolve a recipe by canonical recipe.json id ('jwt-dupkey') or directory name ('jwt_dupkey')."""
    root = RECIPES_ROOT.resolve()
    direct = (root / recipe_id).resolve()
    if str(direct).startswith(str(root) + os.sep) and (direct / "recipe.json").is_file():
        return direct
    for child in sorted(root.iterdir()):
        spec_path = child / "recipe.json"
        if child.is_dir() and spec_path.is_file():
            spec = read_json(spec_path)
            if spec.get("id") == recipe_id or child.name == recipe_id:
                return child.resolve()
    available = sorted(r["id"] for r in list_builtin_recipes())
    import difflib

    hint = difflib.get_close_matches(recipe_id, available, n=1)
    hint_str = f" (did you mean '{hint[0]}'?)" if hint else ""
    raise FileNotFoundError(f"unknown recipe '{recipe_id}'; valid recipe ids: {', '.join(available)}{hint_str}")


def file_map(root: Path) -> dict[str, str]:
    root = Path(root)
    result: dict[str, str] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in {".git", "__pycache__", ".pytest_cache"} and not d.endswith(".egg-info"))
        for fn in sorted(filenames):
            if fn.endswith(".pyc") or fn in {".DS_Store"}:
                continue
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            result[rel] = sha256_file(full) if not full.is_symlink() else "symlink"
    return dict(sorted(result.items()))


def pack_hash(pack_dir: Path) -> tuple[str, dict[str, str]]:
    fmap = file_map(pack_dir)
    return sha256_obj(fmap), fmap


def diff_file_maps(old: dict[str, str], new: dict[str, str], limit: int = 6) -> list[str]:
    changes: list[str] = []
    for rel in sorted(set(old) | set(new)):
        if rel not in old:
            changes.append(f"added {rel}")
        elif rel not in new:
            changes.append(f"removed {rel}")
        elif old[rel] != new[rel]:
            changes.append(f"modified {rel}")
        if len(changes) >= limit:
            break
    return changes


def load_pack(pack_dir: Path) -> dict[str, Any]:
    pack_dir = Path(pack_dir).resolve()
    path = pack_dir / PACK_FILENAME
    if not path.is_file():
        alt = pack_dir / "recipe.json"
        if alt.is_file():
            path = alt
        else:
            raise FileNotFoundError(f"{PACK_FILENAME} not found in {pack_dir}")
    raw = read_json(path)
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a JSON object")
    for key in ("name", "target_file", "function"):
        if not raw.get(key) or not isinstance(raw[key], str):
            raise ValueError(f"pack.json requires non-empty string field {key!r}")
    policy = dict(DEFAULT_POLICY)
    policy.update(raw.get("policy") or {})
    cfg: dict[str, Any] = {
        "name": raw["name"],
        "version": str(raw.get("version", "0.1.0")),
        "target_file": raw["target_file"],
        "function": raw["function"],
        "tier1_cmd": raw.get("tier1_cmd"),
        "heldout_cmd": raw.get("heldout_cmd") or ("{python} {pack}/heldout.py" if (pack_dir / "heldout.py").is_file() else None),
        "positives": list(raw.get("positives") or ["positives/*.py"]),
        "negatives": list(raw.get("negatives") or ["negatives/*.py"]),
        "policy": policy,
        "violated_exit_codes": [int(x) for x in (raw.get("violated_exit_codes") or [1])],
        "seeds": [int(s) for s in (raw.get("seeds") or DEFAULT_SEEDS)],
        "frozen_paths": list(raw.get("frozen_paths") or ["tests"]),
        "image": raw.get("image") or "python:3.12-slim",
        "recipe_id": raw.get("recipe_id"),
        "contract": raw.get("contract"),
    }
    return cfg


def evaluate_calibration(matrix_summary: dict[str, Any], policy: dict[str, Any]) -> tuple[bool, list[str]]:
    """Evaluate calibration from numeric summary fields (never from a precomputed bool)."""
    failures: list[str] = []
    n_bad = int(matrix_summary.get("n_bad") or 0)
    n_valid = int(matrix_summary.get("n_valid") or 0)
    kill_rate = matrix_summary.get("kill_rate")
    cov = matrix_summary.get("decisive_coverage")
    false_rejects = int(matrix_summary.get("false_rejects") or 0)
    unknown_valid = int(matrix_summary.get("unknown_valid") or 0)

    min_bad = int(policy["min_bad_controls"])
    min_valid = int(policy["min_valid_controls"])
    min_kill = float(policy["min_kill_rate"])
    min_cov = float(policy["min_decisive_coverage"])
    max_fr = int(policy["max_false_rejects"])
    max_uv = int(policy["max_unknown_positive"])

    if n_bad < min_bad:
        failures.append(f"n_bad={n_bad} below min_bad_controls={min_bad}")
    if n_valid < min_valid:
        failures.append(f"n_valid={n_valid} below min_valid_controls={min_valid}")
    if kill_rate is None or float(kill_rate) < min_kill:
        failures.append(f"kill_rate={kill_rate} below min_kill_rate={min_kill}")
    if false_rejects > max_fr:
        failures.append(f"false_rejects={false_rejects} above max_false_rejects={max_fr} (valid repairs rejected)")
    if unknown_valid > max_uv:
        failures.append(f"unknown_valid={unknown_valid} above max_unknown_positive={max_uv} (valid controls unmeasured)")
    if cov is None or float(cov) < min_cov:
        failures.append(f"decisive_coverage={cov} below min_decisive_coverage={min_cov} (too many UNKNOWN results)")
    return (len(failures) == 0), failures


def merge_policy_floor(
    pack_policy: dict[str, Any],
    overrides: dict[str, Any] | None = None,
    enforce_floor: bool = True,
) -> dict[str, Any]:
    """When a pack policy is present (enforce_floor=True), overrides may only make it stricter.
    For ad-hoc runs without a pack, overrides set the policy directly on top of DEFAULT_POLICY.
    """
    merged = dict(DEFAULT_POLICY)
    merged.update(pack_policy or {})
    for k, v in (overrides or {}).items():
        if v is None:
            continue
        if not enforce_floor:
            merged[k] = type(merged[k])(v)
        elif k in ("min_kill_rate", "min_decisive_coverage", "min_bad_controls", "min_valid_controls"):
            merged[k] = max(merged[k], type(merged[k])(v))
        elif k in ("max_false_rejects", "max_unknown_positive"):
            merged[k] = min(merged[k], int(v))
    return merged


def check_pack_integrity(pack_dir: Path, workspace: Path | None) -> dict[str, Any]:
    """Pack placement and leak checks (analog of upstream C2 adapted for CI verifier packs)."""
    pack_dir = Path(pack_dir).resolve()
    failures: list[str] = []

    pack_outside_workspace = True
    if workspace is not None:
        ws = Path(workspace).resolve()
        try:
            pack_dir.relative_to(ws)
            pack_outside_workspace = False
        except ValueError:
            pack_outside_workspace = True
        if not pack_outside_workspace:
            failures.append(f"pack directory {pack_dir} is inside target workspace {ws}; held-out files would be visible to candidate code")

    scanned = 0
    leaks: list[str] = []
    for dirpath, dirnames, filenames in os.walk(pack_dir, followlinks=False):
        dirnames[:] = [d for d in dirnames if d != ".git" and d != "__pycache__"]
        for fn in sorted(filenames):
            if not fn.endswith((".py", ".json")):
                continue
            p = Path(dirpath) / fn
            scanned += 1
            text = p.read_text(encoding="utf-8", errors="replace")
            rel = p.relative_to(pack_dir).as_posix()
            for marker in CONFLICT_MARKERS:
                if marker in text:
                    leaks.append(f"unresolved conflict marker in {rel}")
            # pack.json / recipe.json hold command strings (e.g. /Users/.../bin/python -m pytest),
            # which are legitimate interpreter paths; all pack files remain hash-bound in stamps.
            if fn not in {"pack.json", "recipe.json"}:
                for marker in HOST_PATH_MARKERS:
                    if marker in text:
                        leaks.append(f"build-host absolute path marker {marker!r} in {rel}")
    if leaks:
        failures.extend(sorted(set(leaks))[:8])

    return {
        "passed": len(failures) == 0,
        "pack_outside_workspace": pack_outside_workspace,
        "scanned_files": scanned,
        "failures": failures,
    }


def init_recipe(
    recipe_id: str,
    out_dir: Path,
    target_file: str | None = None,
    function: str | None = None,
    tier1_cmd: str | None = None,
    force: bool = False,
) -> Path:
    """Materialize a runnable starter pack into out_dir."""
    src_dir = get_recipe_dir(recipe_id)
    spec = read_json(src_dir / "recipe.json")
    out_dir = Path(out_dir).resolve()
    if out_dir.exists() and any(out_dir.iterdir()) and not force:
        raise FileExistsError(f"target directory {out_dir} is not empty (pass --force to overwrite)")

    out_dir.mkdir(parents=True, exist_ok=True)
    for item in ("positives", "negatives"):
        dst = out_dir / item
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src_dir / item, dst)
    for fname in ("heldout.py", "property_check.py", "poc_check.py", "reference.py", "vulnerable.py", "_isolated_runner.py"):
        shutil.copy2(src_dir / fname, out_dir / fname)

    tf = target_file or spec["target_file"]
    fn = function or spec["function"]
    policy = dict(DEFAULT_POLICY)
    policy.update(spec.get("policy") or {})

    # If target_file differs from recipe default, pre-existing --workspace target file is untouched;
    # user must supply a workspace whose file at target_file matches the reference module shape or use --cmd.
    pack_json = {
        "name": spec["name"] if out_dir.name == spec["id"] else f"{spec['name']}-{out_dir.name}",
        "version": "0.1.0",
        "recipe_id": spec["id"],
        "target_file": tf,
        "function": fn,
        "contract": spec["contract"],
        "tier1_cmd": tier1_cmd if tier1_cmd is not None else spec["tier1_cmd"],
        "heldout_cmd": spec["heldout_cmd"],
        "positives": ["positives/*.py"],
        "negatives": ["negatives/*.py"],
        "policy": policy,
        "violated_exit_codes": [int(x) for x in spec.get("violated_exit_codes", [1])],
        "seeds": spec["seeds"],
        "frozen_paths": spec.get("frozen_paths", ["tests"]),
        "image": spec.get("image", "python:3.12-slim"),
    }
    write_json(out_dir / PACK_FILENAME, pack_json)

    (out_dir / "PACK_NOTES.md").write_text(
        f"# Starter pack: {spec['title']}\n\n"
        f"**Contract**\n\n{spec['contract']}\n\n"
        f"- Target function: `{fn}` in workspace file `{tf}`\n"
        f"- Tier-1 command under audit: `{pack_json['tier1_cmd']}`\n"
        f"- Tier-2 held-out verifier: `{pack_json['heldout_cmd']}` (runs from pack dir, never inside agent workspace)\n\n"
        "## Calibrate your existing verifier\n\n"
        "Replace `tier1_cmd` in `pack.json` (or pass `--cmd`) with your repository's existing security test command, "
        "for example `python3 tests/test_security.py` or `pytest tests/security -q`. Then run:\n\n"
        "```bash\n"
        f"envcert audit --pack {out_dir.name} --workspace <your-workspace> --out audit.json\n"
        "# exit 0 = verifier calibrated against policy; exit 2 = NOT calibrated (see audit.json failures)\n"
        f"envcert stamp --audit audit.json --pack {out_dir.name} --out stamp.json\n"
        f"envcert verify --stamp stamp.json --pack {out_dir.name} --workspace <candidate-workspace> --base-workspace <base-workspace>\n"
        "```\n\n"
        "## Keep held-out files out of agent reach\n\n"
        "Keep this pack directory outside the repository checkout the coding agent edits (or mount it read-only "
        "only inside CI). Never commit `heldout.py`, `positives/`, or `negatives/` into an agent-writable test directory.\n",
        encoding="utf-8",
    )
    return out_dir
