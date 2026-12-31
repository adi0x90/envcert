---
name: envcert
description: Calibrate a security verifier (test suite, PoC script, or Semgrep rule) against bypass mutants and positive controls, certify it with a drift-bound stamp, and gate agent-written patches on sealed mechanism checks. Use when reviewing or merging AI-generated security fixes, auditing whether a security test suite catches bypasses, or running CI verification of agent patches.
---

# envcert verifier calibration and gate

`envcert` is a deterministic verifier audit and patch-verification tool. Grading does not call a model and needs no API keys.

## Core loop

1. Calibrate an existing verifier (its exit `0` means the candidate is accepted as valid):
   ```bash
   envcert audit --pack <pack-dir> --workspace <repo> --cmd "pytest tests/security -q" --out audit.json
   ```
   - Exit `0`: verifier meets pack calibration policy (`calibrated=true`).
   - Exit `2`: verifier is NOT calibrated (`calibrated=false`, reasons in `calibration_failures`). Do not gate merges on it.

2. Issue a stamp only from a passing audit (keep `stamp.json` and `audit.json` outside the pack directory):
   ```bash
   envcert stamp --audit audit.json --pack <pack-dir> --out stamp.json
   ```
   - Exit `0` with `level="verifier_calibrated"`: stamp issued.
   - Exit `2` with `level="NOT_CERTIFIED"`: refused; read `refusal_reason`. Never edit a `NOT_CERTIFIED` file into a stamp.

3. Verify a candidate patch or checkout against the stamped mechanism pack:
   ```bash
   envcert verify --pack <pack-dir> --stamp stamp.json --repo . --base origin/main --head HEAD --out verdict.json --sarif envcert.sarif
   ```
   - Exit `0` (`VERIFIED`): all required checks returned `HOLDS` under a valid stamp.
   - Exit `1` (`REFUTED`): a check returned `VIOLATED` (mechanism counterexample, frozen base test regression, or modification to `frozen_paths`). Report the failing check detail and fix source code, never tests or held-out files.
   - Exit `2` (`INCONCLUSIVE`): stamp invalid/drifted/expired, `UNKNOWN` check result (timeout or runner exit code not in `violated_exit_codes`), pre-existing base failures without opt-in, or containment unavailable. Treat `INCONCLUSIVE` as unverified, never as verified and never as proof that the patch caused a defect.

## Rules when assisting a user

- Never edit files in `frozen_paths` (default `tests/`), the certified pack directory, `stamp.json`, or `audit.json` to make a patch pass. Run tests from base; the gate restores frozen tests and flags modifications anyway.
- Never pass `--min-kill-rate` or pack policy overrides to try to lower thresholds (the tool ignores relaxation below pack policy). If calibration fails, improve test cases to kill surviving mutants without rejecting `positives/`.
- Keep held-out pack directories (`heldout.py`, `positives/`, `negatives/`) outside the agent-writable repository or mount them read-only only inside CI.
- `--runner local` does NOT isolate network access; `network_isolated` will be `false`. For network-less execution use `--runner docker` (requires a running Docker daemon; the tool fails closed with exit `2` rather than silently falling back to local execution).
- Use `--advisory` only for shadow pilots; an `advisory_unstamped` result is not a verified gate result.
