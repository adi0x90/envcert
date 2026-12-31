# Mechanism recipe packs

`envcert` ships four self-contained mechanism recipe packs in this directory.

Each pack is a plain directory containing:
- `recipe.json`: pack manifest (`name`, `target_file`, `function`, `contract`, `tier1_cmd`, `heldout_cmd`, `policy`, `seeds`). Once initialized into a workspace directory via `envcert recipes init`, the manifest is written as `pack.json`.
- `reference.py` and `vulnerable.py`: clean reference implementation and vulnerable baseline used by the demo and self-audit.
- `positives/`: known-good repairs (reference and an independently structured alternate). A calibrated verifier must accept all of them (`false_rejects == 0`, `unknown_valid == 0`).
- `negatives/`: known-bad bypass shortcuts or over-blocking stubs. A calibrated verifier must kill them at `kill_rate >= policy.min_kill_rate` (and never by returning `UNKNOWN` on everything, bounded by `min_decisive_coverage`).
- `property_check.py`: Tier-1 property verifier (generator A).
- `heldout.py`: Tier-2 held-out verifier (independent generator B, plus fixed boundary ground-truth assertions). Never imports Tier-1 generator code and never lives inside the candidate workspace.
- `poc_check.py`: weak PoC-only verifier provided to demonstrate what fails calibration.

## Using them directly

Built-in directories are accepted by `--pack` even before `recipes init` (if `pack.json` is absent, `envcert` reads `recipe.json`). To adapt a pack to your own repository, run `envcert recipes init <id> --out <dir>` so you have an editable `pack.json` outside the tool's source tree.

Keep packs outside the directory your coding agent can read or edit. In CI, mount packs read-only into a separate container path (`/pack:ro` with Docker runner) and keep stamps in CI-owned storage protected by `ENVCERT_SIGNING_KEY`.
