# EnvCert

[![CI](https://github.com/adi0x90/envcert/actions/workflows/test.yml/badge.svg)](https://github.com/adi0x90/envcert/actions/workflows/test.yml)
[![GitHub Marketplace](https://img.shields.io/badge/GitHub%20Marketplace-EnvCert%20verifier%20gate-green.svg)](https://github.com/marketplace/actions/envcert-verifier-gate)
[![PyPI](https://img.shields.io/pypi/v/envcert-tool.svg)](https://pypi.org/project/envcert-tool/)

**Find the bugs your tests would still let through.** EnvCert runs a PR's Python
tests against the merge base, the patch, and small mutations of the changed code.
Any mutation the suite still accepts shows up in the dashboard with a diff, an
input that separates it from the patch, and an optional regression test.

In this PR, all three tests pass on the patch. They also pass if free shipping
starts at $49 instead of $50. The **Variants** tab surfaces the missed boundary
and shows the $49 case that catches it.

![EnvCert showing the missed change from 50 to 49, the different results for a $49 order and the test that caught it on rerun](docs/screenshots/missed-variant.png)

[Run the shipping example](docs/GETTING-STARTED.md#see-a-missing-test-in-the-dashboard) · [Inside a review](#inside-a-review) · [Install](#install) · [Marketplace Action](https://github.com/marketplace/actions/envcert-verifier-gate)

| Goal | Start here | What you get |
| --- | --- | --- |
| Review Python PRs locally | [Dashboard](docs/DASHBOARD.md) | Per-test and per-variant results for any PR. No pack required. |
| Run on selected PRs in CI | [GitHub Actions](docs/PR-REVIEW.md) | Label or diff-size selection, job summary, and HTML/JSON reports. |
| Calibrate a security verifier and gate patches | [Verifier calibration & gate](#verifier-calibration-and-patch-gate) | Kill-rate audit against controls, drift-bound stamp, and fail-closed `verify` gate. |
| Gate patches on GitHub with the calibrated verifier | [GitHub Action gate](#github-action-gate) | Composite Marketplace Action with verdict outputs, blocking or shadow modes, and SARIF. |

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
[scripts/ci_gate.sh](scripts/ci_gate.sh) against an operator-calibrated pack and
stamp. It gates PoCs, property checks, and Semgrep-style verifiers — it is
distinct from the label/diff-selected PR test-review workflow generated by the
dashboard ([GitHub Actions](#github-actions) · [docs/PR-REVIEW.md](docs/PR-REVIEW.md)).

Requires Python 3.11–3.13 on the runner (GitHub-hosted `ubuntu-24.04` qualifies).
Keep the pack and stamp **outside the candidate repository** so a candidate patch
cannot rewrite the checks it is judged by. Pin `uses:` to a release tag or a full
commit SHA in your own workflows.

#### 1-minute offline demo (no API keys, no Docker)

Paste into `.github/workflows/envcert-gate-demo.yml` and run manually from
**Actions → envcert-gate-demo → Run workflow**. The prepare step runs EnvCert's
self-checking offline demo, which builds a `jwt-dupkey` pack, calibrates the
property verifier, issues `stamp.json`, and commits a genuine fix and a naive
fix in a temporary sample repository. The job then checks both through the
Action and asserts their verdicts via step outputs:

```yaml
name: envcert-gate-demo
on:
  workflow_dispatch:

permissions:
  contents: read

jobs:
  gate:
    runs-on: ubuntu-24.04
    steps:
      - name: Build demo pack, stamp, and sample commits
        id: demo
        run: |
          set -euo pipefail
          python3 -m pip install --disable-pip-version-check envcert-tool==0.1.4
          d="$RUNNER_TEMP/envcert-gate-demo"
          envcert demo --out-dir "$d"
          python3 - "$d" <<'PY'
          import json, os, pathlib, sys
          d = pathlib.Path(sys.argv[1])
          commits = json.loads((d / "demo-summary.json").read_text())["commits"]
          with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
              for key, val in {
                  "pack": str(d / "pack"),
                  "stamp": str(d / "stamp.json"),
                  "repo": str(d / "sample-repo"),
                  "base_sha": commits["base"],
                  "good_sha": commits["fix-good"],
                  "naive_sha": commits["fix-naive"],
              }.items():
                  out.write(f"{key}={val}\n")
          PY

      - name: Verify genuine fix (blocking mode)
        id: good
        uses: adi0x90/envcert@v0.1.4
        with:
          mode: git
          repo: ${{ steps.demo.outputs.repo }}
          base: ${{ steps.demo.outputs.base_sha }}
          head: ${{ steps.demo.outputs.good_sha }}
          pack: ${{ steps.demo.outputs.pack }}
          stamp: ${{ steps.demo.outputs.stamp }}
          runner: local
          block-on-fail: "true"

      - name: Verify naive fix (shadow mode so the demo can inspect outputs)
        id: naive
        uses: adi0x90/envcert@v0.1.4
        with:
          mode: git
          repo: ${{ steps.demo.outputs.repo }}
          base: ${{ steps.demo.outputs.base_sha }}
          head: ${{ steps.demo.outputs.naive_sha }}
          pack: ${{ steps.demo.outputs.pack }}
          stamp: ${{ steps.demo.outputs.stamp }}
          runner: local
          block-on-fail: "false"

      - name: Assert both verdicts
        run: |
          test "${{ steps.good.outputs.verdict }}" = "VERIFIED"
          test "${{ steps.good.outputs.raw-exit-code }}" = "0"
          test "${{ steps.naive.outputs.verdict }}" = "REFUTED"
          test "${{ steps.naive.outputs.raw-exit-code }}" = "1"
          echo "Good fix: ${{ steps.good.outputs.verdict }}; naive fix: ${{ steps.naive.outputs.verdict }}"
```

The `runner: local` default is for portability and does not isolate candidate
network access. For untrusted candidate code, use `runner: docker` in both your
operator `envcert audit` / `envcert stamp` commands and the Action so the
stamp's runner binding matches verification.

#### Production `pull_request` workflow

In production, an operator (or a separate protected pipeline with no PR-authored
code execution) produces the pack and stamp offline and publishes them as
immutable release artifacts. Pin their SHA-256 digests in the workflow, then:

```yaml
name: EnvCert verifier gate
on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  security-events: write  # required for upload-sarif: true (public repos; GHAS for private)

jobs:
  verify-patch:
    runs-on: ubuntu-24.04
    steps:
      - uses: actions/checkout@d23441a48e516b6c34aea4fa41551a30e30af803 # v6
        with:
          fetch-depth: 0
          persist-credentials: false

      # Replace with your own trusted artifact URLs and SHA-256 digests.
      # Never download pack or stamp from a location the candidate PR can modify.
      - name: Fetch operator-certified pack and stamp
        env:
          PACK_URL: "https://example.com/envcert/trusted-pack.tar.gz"
          STAMP_URL: "https://example.com/envcert/stamp.json"
          PACK_SHA256: "<64-hex-sha256-of-trusted-pack.tar.gz>"
          STAMP_SHA256: "<64-hex-sha256-of-stamp.json>"
        run: |
          set -euo pipefail
          dest="$RUNNER_TEMP/envcert-trusted"
          mkdir -p "$dest"
          curl -fsSL "$PACK_URL" -o "$dest/pack.tar.gz"
          curl -fsSL "$STAMP_URL" -o "$dest/stamp.json"
          printf '%s  %s\n' "$PACK_SHA256" "$dest/pack.tar.gz" | sha256sum -c -
          printf '%s  %s\n' "$STAMP_SHA256" "$dest/stamp.json" | sha256sum -c -
          tar -xzf "$dest/pack.tar.gz" -C "$dest"

      - name: Gate candidate patch
        id: gate
        uses: adi0x90/envcert@v0.1.4
        with:
          mode: git
          repo: ${{ github.workspace }}
          base: ${{ github.event.pull_request.base.sha }}
          head: ${{ github.event.pull_request.head.sha }}
          pack: ${{ runner.temp }}/envcert-trusted/pack
          stamp: ${{ runner.temp }}/envcert-trusted/stamp.json
          runner: docker
          image: python:3.12-slim
          block-on-fail: "true"
          upload-sarif: "true"
          out: ${{ runner.temp }}/envcert-verdict.json
          sarif-file: ${{ runner.temp }}/envcert.sarif

      # Runs even when block-on-fail stopped the gate above.
      - name: Report verdict summary
        if: ${{ always() }}
        run: |
          echo "verdict=${{ steps.gate.outputs.verdict }}"
          echo "raw-exit-code=${{ steps.gate.outputs.raw-exit-code }}"
          echo "exit-code=${{ steps.gate.outputs.exit-code }}"
          echo "report=${{ steps.gate.outputs.report-path }}"
```

To prepare a Docker-bound stamp offline for the production example, run
`envcert audit --pack ... --runner docker --image python:3.12-slim` and then
`envcert stamp --audit audit.json --pack ... --runner docker --image python:3.12-slim`
(see [`stamp`](#stamp) and [`verify`](#verify) for `--base-sha`,
`--pin-base-sha`, HMAC signing, and TTL options).

#### Modes, defaults, and outputs

| `mode` | What runs | Required inputs beyond `pack` |
| --- | --- | --- |
| `audit` | `envcert audit` — calibrate the verifier on kill rate and false rejects; emits `CALIBRATED` or `NOT_CALIBRATED` | `workspace` (defaults to `.`, containing the target file) |
| `verify` (alias `verify-workspace`) | `envcert verify` on a candidate directory | `stamp` unless `advisory: "true"` |
| `git` (alias `verify-git`) | `envcert verify` between git revisions (`base` and `head` or `patch`) | `base`, plus `stamp` unless `advisory: "true"` |

Any other `mode` value fails with exit code `2`. Boolean inputs (`advisory`,
`block-on-fail`, `upload-sarif`) must be literal `"true"` or `"false"`; misspellings
such as `"yes"` or `"True"` fail with exit code `2` instead of silently behaving
as `false`.

**Failure policy:**

- `block-on-fail: "false"` (default) is shadow mode: verifier verdicts
  (`REFUTED`, `INCONCLUSIVE`) and non-calibrated audits (`NOT_CALIBRATED`) still
  write all reports and outputs but let the workflow step exit `0`.
- `block-on-fail: "true"` propagates the `envcert` exit code (`0` verified /
  calibrated, `1` refuted verify, `2` inconclusive or not-calibrated audit).
- **Configuration errors always exit `2` even when `block-on-fail` is `false`**:
  non-existent `pack` directory, missing/non-existent `stamp` in non-advisory
  verify, missing `base` in git mode, non-existent `workspace`, invalid `mode`,
  or malformed booleans/`runner` fail closed and report `verdict: INCONCLUSIVE`.
- Runner output paths (`out`, `sarif-file`) are resolved to absolute paths and
  their parent directories are created. `upload-sarif: "true"` uploads
  `sarif-path` via a SHA-pinned `github/codeql-action/upload-sarif` step (it runs
  even when the gate step failed under `block-on-fail: "true"`).

| Output | Value |
| --- | --- |
| `verdict` | `CALIBRATED` / `NOT_CALIBRATED` for completed `audit`; `VERIFIED` / `REFUTED` / `INCONCLUSIVE` for `verify`; `INCONCLUSIVE` on configuration errors |
| `raw-exit-code` | Unmasked `envcert` exit code (`0`, `1`, or `2`) |
| `exit-code` | Effective Action exit code after applying `block-on-fail` |
| `report-path` | Absolute path to the JSON report |
| `markdown-path` | Absolute path to the Markdown report |
| `sarif-path` | Absolute path to the SARIF 2.1.0 file |

`outputs` and the expanded mode names require `v0.1.2` or newer (earlier
`v0.1.x` releases only accepted `verify` and `git` and exposed no step outputs).

For local non-Action runs, use the CLI directly
(`uvx --from envcert-tool envcert audit ...`, `stamp ...`, `verify ...`) — see
[`audit`](#audit), [`stamp`](#stamp), and [`verify`](#verify).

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

## Related tools

- [`consent-ledger`](https://github.com/adi0x90/consent-ledger) ([Consent Ledger Gate on Marketplace](https://github.com/marketplace/actions/consent-ledger-gate)) —
  human-approval reference monitor and action ledger for AI agent tool calls,
  with CI lint/diff/replay gates for authority-matrix policies.
- [`asrci`](https://github.com/adi0x90/asrci) ([PyPI](https://pypi.org/project/asrci/)) —
  zero-dependency statistics for attack-success-rate claims (Wilson/Clopper–Pearson
  intervals, zero-event bounds, grader FPR/FNR correction, cluster intervals, SPRT).
- [`asrcard`](https://github.com/adi0x90/asrcard) ([asrcard ASR log audit on Marketplace](https://github.com/marketplace/actions/asrcard-asr-log-audit)) —
  offline audit of garak and Inspect eval logs for denominator/evidence consistency,
  emitting the five-number ASR Reporting Card with `asrci` math.

## Development and license

Run `make test` to execute the test suite. See [docs/RELEASE.md](docs/RELEASE.md)
for wheel builds and release checks.

[MIT](LICENSE), copyright Aditya Gupta. See [NOTICE](NOTICE) for attribution and
[SPEC.md](SPEC.md) for the grading contract.
