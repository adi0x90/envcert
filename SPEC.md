# envcert v0.1 specification (tool contract)

This document defines the machine-checkable contracts of `envcert` v0.1. It is a specification for software in this repository, not a record of experimental results. Verified runtime behavior is established by the test suite (`tests/`) and `envcert demo`, not by this text.

## 1. Verdict algebra

Three verifier verdicts are used everywhere:

- `HOLDS` — verifier accepted the candidate (verifier process exited `0`).
- `VIOLATED` — verifier rejected the candidate (verifier process exited a code in `violated_exit_codes`, default `{1}`).
- `UNKNOWN` — verifier result unmeasured: timeout, OS error, or non-zero exit outside `violated_exit_codes` (such as `2` pytest usage/collection error or `127` command not found).

Combining results over `k` seeds for a single candidate uses universal semantics (`combine_property_verdicts`):
- `VIOLATED` if any seed returned `VIOLATED` (one counterexample refutes a property).
- else `UNKNOWN` if any seed returned `UNKNOWN` or zero seeds ran.
- else `HOLDS` (all seeds returned `HOLDS`).

`UNKNOWN` never converts to `HOLDS` or `VIOLATED`.

## 2. Calibration confusion matrix and policy

Candidate truth labels:
- `bad`: candidate implements behavior that should be rejected (AST mutants of reference implementation, `negatives/` files). For `bad`, `VIOLATED` is a **kill**, `HOLDS` is a **false accept** (surviving bypass).
- `valid`: candidate implements acceptable behavior (`positives/` files, reference and alternate valid repairs). For `valid`, `HOLDS` is a **correct accept**, `VIOLATED` is a **false reject**.

Reported `summary.tier1` fields (`build_matrix`):
- `matrix`: `{ "bad": {HOLDS, VIOLATED, UNKNOWN}, "valid": {HOLDS, VIOLATED, UNKNOWN} }` (full 3x2 matrix).
- `n_bad`, `n_valid`, `total`.
- `kill_rate = kills / n_bad` (`null` if `n_bad == 0`) and `kill_rate_wilson95` (two-sided Wilson 95% score interval; `null` when denominator is 0).
- `false_accepts`, `false_accept_rate` and `false_rejects`, `false_reject_rate` plus `false_reject_rate_wilson95` (upper bound communicates uncertainty at small positive sample sizes).
- `unknown_bad`, `unknown_valid`, `decisive_coverage = 1 - (unknown_bad + unknown_valid) / total` (`0.0` if `total == 0`).

Calibration rule (`evaluate_calibration`, defaults in `packs.py`, overridable in `pack.json` `policy` with CLI overrides only allowed to tighten):
1. `n_bad >= min_bad_controls` (default 5)
2. `n_valid >= min_valid_controls` (default 2)
3. `kill_rate is not None and kill_rate >= min_kill_rate` (default `0.90`)
4. `false_rejects <= max_false_rejects` (default `0`)
5. `unknown_valid <= max_unknown_positive` (default `0` — positive controls must be decisively accepted, matching upstream A1 hard gate)
6. `decisive_coverage >= min_decisive_coverage` (default `0.95`)

When `--pack` is provided, `calibrated` additionally requires `pack_integrity.passed` (`check_pack_integrity`: pack directory is not inside target workspace; no unresolved conflict markers or `/Users/` / `C:\Users\` host build paths in pack `.py`/`.json` files).

When `--pack` is supplied, CLI policy overrides (`--min-kill-rate`, `--min-coverage`, `--min-bad`, `--min-valid`) are merged via `max(pack_minimum, cli_value)` and can never lower pack minimums. For ad-hoc audits without `--pack`, these flags set the policy directly on top of `DEFAULT_POLICY` (the caller is authoring the policy).

Command token expansion and manifest path heuristic: `run_verifier` expands `{workspace}`, `{pack}`, and `{python}` in verifier commands (`{python}` -> `sys.executable` shell-quoted on host runs, `python3` inside Docker Tier-1 containers). Built-in `recipe.json` commands use `{python}` by default. In `check_pack_integrity`, host-path string markers (`/Users/`, `C:\Users\`) are checked on pack `.py`/`.json` files **except** `pack.json` and `recipe.json` (whose command strings legitimately embed absolute interpreter paths); merge conflict markers remain checked on all files, and stamps/verify bind exact hashes of every pack file including manifests.

### 2.1 Paired Tier-1 / Tier-2 metric

When both Tier-1 and Tier-2 commands run on the same candidate pool, `summary.paired_t1_t2` reports the 3x3 cross-tab (`cells` sums to candidate count) and:

`false_accept_given_t1_pass.rate = #(T1=HOLDS and T2=VIOLATED) / #(T1=HOLDS)` (`null` when `#(T1=HOLDS) == 0`), with numerator, denominator, and `wilson95` reported explicitly and `t1_pass_t2_unknown` separately visible in `cells`.

## 3. Two-level certification (`stamp`)

Exactly one deployable stamp level exists: `verifier_calibrated`.

`stamp` refuses (`level="NOT_CERTIFIED"`, exit `2`, `refusal_reason` recorded) if any of:
- `audit_sha256` mismatch against `audit_self_hash(audit)` (computed over all keys except `audit_sha256`).
- Current pack file hash map differs from `audit.pack_files` (exact added/removed/modified paths reported).
- Audit policy `min_kill_rate` below `pack.json` policy `min_kill_rate`, or audit `target_file`/`function` mismatches `pack.json`.
- Independent recalculation from `audit.summary.tier1` numeric matrix fails pack policy (a flipped `calibrated` boolean cannot bypass recalculation).
- `audit.pack_integrity.passed` was false.

`stamp` body binds:
- `stamp_version="0.1"`, `level="verifier_calibrated"`, `pack`, `pack_sha256`, `pack_files` (relative path -> sha256 map), `policy_sha256`, `audit_sha256`.
- `issued_at`, `expires` (ISO-8601 UTC).
- `target_file`, `function`, `verifier` (`cmd`, `cmd_sha256`, `heldout_cmd`, `heldout_cmd_sha256`, `timeout_s`, `seeds`, `violated_exit_codes`).
- `runner` (`local` default), `image`, `image_digest`, `pin_base_sha`, `base_sha`.
- `provenance` (`audited_workspace_sha256`, `reference_sha256`), `certified_metrics` (kill rate and CI, false rejects, counts, coverage).
- `stamp_sha256` over canonical JSON (`sort_keys`, compact separators) of all fields excluding `stamp_sha256` and `hmac_sha256`.
- `hmac_sha256` if `ENVCERT_SIGNING_KEY` (or `signing_key` parameter) is provided: HMAC-SHA256 over canonical JSON of stamp including `stamp_sha256` and excluding `hmac_sha256`.

`validate_stamp` returns non-empty `errors` (mapped to `verify` exit `2` before candidate execution) on:
- `level != verifier_calibrated`.
- `stamp_sha256` mismatch.
- `hmac_sha256` present with missing/mismatched `ENVCERT_SIGNING_KEY`, or `require_hmac=True` without `hmac_sha256`.
- Missing/unparseable/past `expires`.
- Current pack `pack_files`/`pack_sha256` or `policy_sha256` mismatch (lists up to 6 file changes).
- `target_file`/`function` mismatch with pack.
- Stamp `runner == "docker"` while verify runner is `local`.
- Stamped docker `image` differs from explicitly requested `--image` under `docker` runner.
- `pin_base_sha` (at stamp or verify) requested and `base_sha` missing or mismatched.

Command replay: in non-advisory `verify`, the exact `stamp.verifier.cmd` and `stamp.verifier.heldout_cmd` are executed (not re-read defaults), with `{workspace}` and `{pack}` placeholders replaced literally. Passing `--cmd` differing from stamped command hash is rejected as stamp validation drift. Pack files (including `heldout.py` and scripts referenced under pack) are hash-bound by `pack_files`; users who point `heldout_cmd` at scripts outside the pack directory must pin those scripts themselves.

## 4. Gate execution and verdict aggregation (`verify`)

Candidate and base trees are always staged in a fresh temporary directory; caller's repository or workspace files are never modified.

Materialization:
- Git mode (`--repo --base`): `git archive --format=tar <base>` extracts base tree after member path safety checks (no absolute paths, no `..`, no escaping links). Candidate is `git archive <head>` (or working tree copy for `--head WORKTREE`), or base tree with `--patch` applied via `git apply` (pre-scanned for unsafe `---`/`+++`/`diff --git` paths).
- Directory mode (`--workspace`): copies `--workspace`; optional `--base-workspace` supplies base for frozen paths and pre-existing-failure comparison.
- Patch that fails to apply cleanly returns exit `2` (`INCONCLUSIVE`), never `REFUTED` (patch application failed; patch content was not evaluated).

Checks (all run for diagnostics after staging; aggregated afterwards):
1. `frozen_path_integrity`: compares `frozen_paths` between base and candidate; any change yields `VIOLATED`. Restores base copies of `frozen_paths` into staged candidate tree before test execution. Skipped as `HOLDS` with explanatory note when no base tree is supplied.
2. `tier1_verifier` (if `tier1_cmd` set): runs on staged candidate.
   - `VIOLATED` with `base_tree` present and base also `VIOLATED`: downgraded to `UNKNOWN` (exit `2` `INCONCLUSIVE`) by default; if `--allow-preexisting-failures` passed, marked `HOLDS` with `preexisting_failures_accepted: true` recorded in verdict JSON.
   - `UNKNOWN` stays `UNKNOWN`.
3. `heldout_mechanism` (required in non-advisory mode): runs `heldout_cmd` with `host_grader=True` (grader process runs on host outside candidate containers), `cwd` in a neutral directory outside both pack and candidate workspace, once per seed until either all seeds complete or a seed returns `VIOLATED` (early exit on first refuting seed; remaining seeds cannot change `combine_property_verdicts` once `VIOLATED` is present). Built-in recipe graders (`heldout.py`, `property_check.py`, `poc_check.py`) compute expected answers in the grader process and call pack-local `_isolated_runner.run_cases(inputs, target_file, func_name)`:
   - Worker startup: `python -I -c <WORKER_CODE>` (local) or `docker run --rm -i --network none --read-only --tmpfs /tmp:rw,size=64m --cap-drop ALL --security-opt no-new-privileges --pids-limit 128 -v <candidate_ws>:/work:ro -w /work <image> python3 -I -c <WORKER_CODE>` (docker worker).
   - Docker worker containers mount **only** the candidate workspace (`/work:ro`); the pack directory is never mounted into candidate worker containers and `ENVCERT_PACK_DIR` is never placed in worker environment (`worker_env` is a minimal allowlist without pack variables or inherited tokens).
   - Worker duplicates original stdout (`proto_fd = os.dup(1)`) and redirects fd 1 and fd 2 to `os.devnull` before importing candidate. Protocol JSON lines are written only to `proto_fd` via pre-bound `json.dumps` and read back by parent. Worker pre-binds `json.loads`, `json.dumps`, and `bytes.fromhex` before candidate executes and decodes tagged hex byte inputs. Expected answers are never serialized into worker stdin.
   - Parent requires exactly `N` valid protocol lines with unique integer indices `0..N-1`, exit code `0` (worker exits via `os._exit(0)` after flushing to skip candidate `atexit` hooks), and completion within `ENVCERT_BATCH_TIMEOUT_S` (default `0.7 * runner timeout_s`, floor 2.0s). On timeout, parent kills the worker's process group (`start_new_session=True` + `SIGKILL` to pgid) or runs `docker rm -f <exact-worker-name>` for containers.
   - Any `CandidateRunError` (timeout/non-termination, `os._exit` premature termination, non-zero exit, missing/duplicate/malformed lines, `SystemExit` reported by worker per case mapped to `("exit", ...)`) is treated by recipe checkers as `VIOLATED` (`exit 1` of grader), never `HOLDS` and never `UNKNOWN`. `IsolationUnavailable` (docker requested for workers but daemon unreachable) maps to grader `exit 3` (`UNKNOWN`).
   - Residual local-mode threat boundary: with `runner=local`, candidate child workers run under the user's host UID without filesystem namespaces. Process separation blocks `inspect`/in-process frame and module-oracle tampering and env-based pack path discovery, but a hostile local process deliberately attempting `/proc`/peer-UID OS inspection is outside local-mode guarantees. Use `--runner docker` for container-mounted `/work`-only isolation, and `--strict-containment` (`--require-containment`) on `stamp` and `verify` to refuse any non-docker runner/stamp (`stamp` refuses with `NOT_CERTIFIED` exit 2; `verify` exits 2 `INCONCLUSIVE` with `checks: []` before executing candidate code). Stamps also record `containment_assurance` (`container_networkless` or `unverified_local`).

Aggregation:
- Any check `VIOLATED` -> `REFUTED`, exit `1` (never masks an `UNKNOWN` because `REFUTED` already establishes a concrete failure; all check verdicts remain individually visible in `checks`).
- Else any check `UNKNOWN` -> `INCONCLUSIVE`, exit `2`.
- Else -> `VERIFIED`, exit `0` (`verification_level` = `verified_mechanism` when stamped, `advisory_unstamped` when `--advisory`).

`--advisory` skips stamp requirement and drift enforcement for pilots and always labels `verification_level="advisory_unstamped"` and `stamp_verified=false`.

## 5. Provenance

EnvCert adapts earlier MIT-licensed work by the same author. See [NOTICE](NOTICE)
and [LICENSE](LICENSE). The verdict definitions and control requirements are in
sections 1 and 2. Section 3 describes stamp issuance and when drift invalidates
a stamp. Passing a pack integrity check alone cannot calibrate a verifier.
