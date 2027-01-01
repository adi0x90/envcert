# EnvCert

**Find the bugs your tests would still let through.** EnvCert runs a PR's Python
tests against the merge base, the patch, and small mutations of the changed code.
Any mutation the suite still accepts shows up in the dashboard with a diff, an
input that separates it from the patch, and an optional regression test.

In this PR, all three tests pass on the patch. They also pass if free shipping
starts at $49 instead of $50. The **Variants** tab surfaces the missed boundary
and shows the $49 case that catches it.

![EnvCert showing the missed change from 50 to 49, the different results for a $49 order and the test that caught it on rerun](docs/screenshots/missed-variant.png)

[Run the shipping example](docs/GETTING-STARTED.md#see-a-missing-test-in-the-dashboard) · [Inside a review](#inside-a-review) · [Install](#install)

| Goal | Start here | What you get |
| --- | --- | --- |
| Review Python PRs locally | [Dashboard](docs/DASHBOARD.md) | Per-test and per-variant results for any PR. No pack required. |
| Run on selected PRs in CI | [GitHub Actions](docs/PR-REVIEW.md) | Label or diff-size selection, job summary, and HTML/JSON reports. |
| Calibrate a security verifier and gate patches | [Verifier calibration & gate](#verifier-calibration-and-patch-gate) | Kill-rate audit against controls, drift-bound stamp, and fail-closed `verify` gate. |

[Project profiles](docs/PYTHON-PROJECTS.md) · [Release guide](docs/RELEASE.md) · [Security](SECURITY.md)

## Install

Requires Python 3.11–3.13 on macOS or Linux. No third-party runtime dependencies.

From PyPI (the distribution package is `envcert-tool`; the CLI command is `envcert`):

```sh
python3.12 -m pip install envcert-tool
# or run once without installing (with uv):
uvx --from envcert-tool envcert --version
```

Or install from a source checkout:

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/envcert --version
.venv/bin/envcert dashboard
```

Or run straight from a checkout:

```sh
PYTHONPATH=src python3.12 -P -m envcert dashboard
```

## Inside a review

These screenshots follow **sample/shipping #73**, a PR that raises the free
shipping threshold from $45 to $50. Docker runs the tests and variants; the
suggested test comes from a fixture so you can run the example without an API key.

### Compare the same tests on base and patch

The test for the old $45 cutoff fails on base and passes on the patch. The other
two tests pass on both. None checks $49.

![PR tests showing three passes on the patch and a failure at the old cutoff on the base](docs/screenshots/pr-tests.png)

### Check a suggested test against the missed variant

An assertion that charges shipping at $49 passes on the patch and fails on the
$49-cutoff variant, closing the gap.

![Suggested Python assertion for a $49 order, with separate base, patch and variant results](docs/screenshots/suggested-test.png)

<details>
<summary>Jump to any PR with the command palette</summary>

Press **⌘ K** on macOS or **Ctrl K** elsewhere to search repositories, PRs, and
review actions.

![Searching for shipping in Commands with the sample pull request selected](docs/screenshots/commands.png)

</details>

## PR dashboard

`envcert dashboard` starts a local server on loopback and prints a one-time
pairing code in interactive terminals. Paste it into the browser to unlock the
workspace.

- Need another code or a read-only session? Run `envcert dashboard pair`,
  `envcert dashboard pair --viewer`, or add `--repository owner/repo`.
- Revoke active sessions and unused codes with `envcert dashboard revoke`.
- Keep separate databases with `--workspace <name> --port 0` (pass the same
  `--workspace` flag to `pair` and `revoke`).

Typical workflow (with Git, Docker, and `gh` signed in):

1. **Connect** a repository and **Sync** recent PRs.
2. Open a merged or closed PR and click **Run EnvCert**. Inspect the test table
   and expand any missed variant to see its diff and witness input.
3. Optionally [configure OMP](docs/DASHBOARD.md#generate-tests-for-missed-variants)
   (a local model or OpenRouter) to generate assertions for missed variants.
4. Select passing generated tests and click **Preview PR** to rerun them against
   the current default branch and open a [test PR](docs/DASHBOARD.md#open-a-pr-with-selected-tests).

See [docs/DASHBOARD.md](docs/DASHBOARD.md) for access controls, Docker images,
and project profiles.

## GitHub Actions

For private repositories, open **GitHub Actions** in repository settings to
generate a self-contained setup PR. Once merged, apply your selection rules:
EnvCert runs on PRs matching a label (default `envcert`) or exceeding an optional
minimum changed-lines threshold.

Click **Sync** in the dashboard after a workflow run to import its artifacts.
See [docs/PR-REVIEW.md](docs/PR-REVIEW.md) for workflow triggers, variables, and
optional hosted OMP setup.

## Verifier calibration and patch gate

Beyond PR test reviews, EnvCert can audit whether a security test suite, PoC
script, or Semgrep rule actually catches bypasses, issue a drift-bound stamp,
and gate patches against it.

### Try the offline gate demo

Needs only Git and Python (no Docker, GitHub account, or API key):

```sh
demo_dir="$(mktemp -d)"
PYTHONPATH=src python3.12 -P -m envcert demo --out-dir "$demo_dir/gate"
```

The demo creates a temporary repository with a token parser and runs eight checks:

| Step | Command | Result |
| --- | --- | --- |
| 1 | `audit` on a weak PoC script | Exit `2`, `calibrated=false` (bypasses slip past the PoC) |
| 2 | `stamp` on the weak audit | Exit `2`, `level=NOT_CERTIFIED` |
| 3 | `audit` on the property verifier | Exit `0`, `calibrated=true`, 0 false rejects |
| 4 | `stamp` on the passing audit | Exit `0`, `level=verifier_calibrated` |
| 5 | `verify` on a genuine fix | Exit `0`, `VERIFIED` |
| 6 | `verify` on a naive fix that passes the weak PoC | Exit `1`, `REFUTED` |
| 7 | `verify` on a patch that weakens `tests/` | Exit `1`, `REFUTED` (frozen base tests restored, tamper flagged) |
| 8 | `verify` with an edited `stamp.json` | Exit `2`, `INCONCLUSIVE` (no candidate checks run) |

Full outputs land in `$demo_dir/gate/demo-summary.json`.

### Commands and exit codes

| Command | Exit `0` | Exit `1` | Exit `2` |
| --- | --- | --- | --- |
| `envcert audit` | Calibrated under policy | — | Not calibrated, pack integrity failure, or bad input |
| `envcert stamp` | Stamp issued (`verifier_calibrated`) | — | Refused (`NOT_CERTIFIED` written to `--out`) |
| `envcert verify` | `VERIFIED` (all checks `HOLDS`) | `REFUTED` (check `VIOLATED` or frozen-path edit) | `INCONCLUSIVE` (stamp drift/expiry, `UNKNOWN`, containment error, bad input) |
| `envcert demo` | All self-checks passed | Self-check mismatch | Setup or CLI error |

`envcert review` is advisory and writes detailed status to `review.json`.

### `audit`

Audit a verifier command where exit `0` means "candidate accepted" (`HOLDS`):

```sh
# Pack mode (reads target_file, function, policy, positives, negatives, heldout_cmd from pack.json)
envcert audit --pack ./my-pack --workspace ./repo \
  --cmd "python3 tests/test_security.py" \
  --out audit.json --sarif audit.sarif --markdown audit.md

# Ad-hoc mode without a pack
envcert audit --workspace ./repo --file src/auth.py --func verify_token \
  --cmd "pytest tests/security -q" \
  --reference-file /path/to/reference_auth.py \
  --positives alt_fix_1.py alt_fix_2.py --negatives bad_patch_1.py \
  --max-mutants 40 --jobs 4 --out audit.json
```

| Option | Purpose |
| --- | --- |
| `--positives`, `--negatives` | Control files, directories, or globs. Each replaces the target file in a temporary workspace. |
| `--reference-file` | Implementation to mutate (defaults to pack `reference.py` or the current target file). |
| `--heldout-cmd`, `--seeds` | Run a second verifier with `ENVCERT_SEED`. Any violation refutes the candidate. |
| `--jobs N` | Run candidate checks in parallel while keeping result order. |
| `--max-mutants 0` | Skip Python AST mutation and use explicit controls only (works for non-Python targets). |
| `--min-kill-rate`, `--min-coverage`, `--min-bad`, `--min-valid` | Set policy minimums or tighten a pack's minimums. |

Verifier commands can use `{workspace}`, `{pack}`, and `{python}` placeholders
(expanded to `/work`, `/pack`, and `python3` inside Docker).

#### Verifier exit code mapping

Override the rejection exit code via `violated_exit_codes` in `pack.json`.

| Verifier exit | Verdict | Meaning |
| --- | --- | --- |
| `0` | `HOLDS` | Candidate accepted |
| `1` (or in `violated_exit_codes`) | `VIOLATED` | Candidate rejected (assertion failure, test failure, `semgrep --error`) |
| Anything else (`2`, `126`, `127`, timeout) | `UNKNOWN` | Runner, syntax, or collection error — never counted as a kill |

### `stamp`

```sh
envcert stamp --audit audit.json --pack ./my-pack --out stamp.json --ttl-hours 720
```

`stamp` recomputes calibration from the recorded audit matrix and binds the pack
file hashes, policy, commands, target, seeds, runner, image, and expiry (see
[SPEC.md](SPEC.md)). Store `audit.json` and `stamp.json` outside the pack
directory. Set `ENVCERT_SIGNING_KEY` to sign stamps with HMAC-SHA256 and pass
`--require-hmac` to `verify`.

### `verify`

```sh
# Git commits
envcert verify --pack ./my-pack --stamp stamp.json \
  --repo . --base origin/main --head HEAD \
  --out verdict.json --sarif envcert.sarif --markdown verdict.md

# Unapplied diff against base
envcert verify --pack ./my-pack --stamp stamp.json \
  --repo . --base origin/main --patch fix.patch --out verdict.json

# Directory mode (non-git)
envcert verify --pack ./my-pack --stamp stamp.json \
  --workspace ./candidate --base-workspace ./base --out verdict.json
```

`verify` runs three independent checks on staged copies:

1. **Frozen paths.** Edits to protected files (default `["tests"]`) refute the
   patch, and protected files are restored from base before running tests.
2. **Tier 1 verifier.** Runs the stamped command on the candidate. If both base
   and candidate fail, the check returns `UNKNOWN` unless
   `--allow-preexisting-failures` is set.
3. **Held-out mechanism.** Runs the pack's seeded checks and stops on the first
   counterexample. Under `--runner docker`, the candidate mounts read-only in a
   networkless container while the grader runs on the host.

### Built-in mechanism recipes

```sh
envcert recipes list
envcert recipes init jwt-dupkey --out ./my-pack --target-file src/claims_parser.py
```

Each [recipe](src/envcert/recipes/) ships with a reference implementation,
positive and negative controls, a deliberately weak test, and property checks:

| Recipe | Function | Property |
| --- | --- | --- |
| `jwt-dupkey` | `parse_claims(raw)` | Reject duplicate JSON keys at every nesting depth |
| `oauth-path-alias` | `is_allowed_path(raw_path, allowed_prefix)` | Normalize paths and enforce segment boundaries |
| `tenant-isolation` | `get_claim(claims, claim_id, caller_tenant)` | Require exact, case-sensitive tenant and ID match |
| `bounds-failopen` | `length_ok(raw, cap)` | Require ASCII digits and an inclusive nonnegative cap |

Point a recipe at your own module with `--target-file` and `--function`, then
audit your verifier with `--cmd`. For non-Python targets (such as Semgrep rules
via [examples/semgrep_verifier.py](examples/semgrep_verifier.py)), pass
`--max-mutants 0` with explicit controls:

```sh
envcert audit --workspace ./repo --file app/parser.py --func parse_claims \
  --max-mutants 0 --negatives ctrl_bad_patch.py --positives ctrl_good_patch.py \
  --cmd "python3 examples/semgrep_verifier.py --config rules/sec.yml" \
  --min-kill-rate 0.5 --min-bad 1 --min-valid 1
```

## Runners and isolation

- **Local** (default for `audit`): runs in temporary copies with an isolated
  `HOME` and `TMPDIR`. Use `--require-network-isolation` to forbid local runs.
- **Docker** (`--runner docker --image ...`, default `python:3.12-slim`):
  disables networking, drops capabilities, and mounts the candidate and pack
  read-only. Fails closed (`INCONCLUSIVE`) if Docker is unavailable.
- **Pinned base**: pass `--base-sha` and `--pin-base-sha` when stamping to
  require the exact audited base commit during `verify`.

See [SECURITY.md](SECURITY.md) for deployment boundaries and data handling.

## CI Action and agent plugins

### GitHub Action (gate)

The root [action.yml](action.yml) runs `envcert audit` or `envcert verify` via
[scripts/ci_gate.sh](scripts/ci_gate.sh). Keep the pack and stamp outside the
candidate repository; set `block-on-fail: "true"` to fail CI on `REFUTED` or
`INCONCLUSIVE` verdicts (defaults to shadow mode).

From another repository, use the Action by release tag or pinned commit SHA:

```yaml
- uses: adi0x90/envcert@v0.1.0
  with:
    mode: git
    repo: ./candidate
    base: ${{ github.event.pull_request.base.sha }}
    head: ${{ github.event.pull_request.head.sha }}
    pack: ${{ runner.temp }}/trusted-pack
    stamp: ${{ runner.temp }}/stamp.json
    runner: docker
    block-on-fail: "false"
```

From a local checkout, use `uses: ./tools/envcert` with the same inputs:

```yaml
- uses: ./tools/envcert
  with:
    mode: git
    repo: ./candidate
    base: ${{ github.event.pull_request.base.sha }}
    head: ${{ github.event.pull_request.head.sha }}
    pack: ${{ runner.temp }}/trusted-pack
    stamp: ${{ runner.temp }}/stamp.json
    runner: docker
    block-on-fail: "false"
```

### Claude Code and OMP plugins

Install the authoring guard plugin from this checkout:

```sh
# Claude Code
claude plugin marketplace add /path/to/envcert
claude plugin install envcert@envcert-marketplace

# OMP
omp plugin marketplace add /path/to/envcert
omp plugin install envcert@envcert-marketplace
```

Protect pack files, stamps, and held-out controls during agent sessions with
colon-separated globs:

```sh
export ENVCERT_PROTECT="/path/to/pack/**:/path/to/stamp.json"
export ENVCERT_PROTECT_READ="/path/to/pack/heldout.py:/path/to/pack/positives/**:/path/to/pack/negatives/**"
```

## Development and license

Run `make test` to execute the test suite. See [docs/RELEASE.md](docs/RELEASE.md)
for wheel builds and release checks.

[MIT](LICENSE), copyright Aditya Gupta. See [NOTICE](NOTICE) for attribution and
[SPEC.md](SPEC.md) for the grading contract.
