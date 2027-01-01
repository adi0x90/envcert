# EnvCert

**Which bugs would still pass your tests?** EnvCert runs the same Python
tests against the merge base, the proposed patch and small variations of the
patch. The dashboard shows which changes the tests catch and where to add
a regression test.

In this example, all three tests pass on the patch. They also pass when free
shipping starts a dollar early. The **Variants** tab shows how a $49 order
exposes the difference.

![EnvCert showing the missed change from 50 to 49, the different results for a $49 order and the test that caught it on rerun](docs/screenshots/missed-variant.png)

[Run the shipping example](docs/GETTING-STARTED.md#see-a-missing-test-in-the-dashboard) · [Explore the dashboard](#inside-a-review) · [Install](#install)

| Goal | Start here | What you get |
| --- | --- | --- |
| Review a Python PR | [Dashboard](docs/DASHBOARD.md) | Advisory results per test and variant. No test pack required. |
| Automate selected reviews | [GitHub Actions](docs/PR-REVIEW.md) | Label or size rules, job summary and downloadable reports. |
| Evaluate a verifier and enforce a policy | [Calibration and verification](#commands-and-exit-codes) | An audit of known controls, a stamp for a calibrated verifier and a separate patch verdict. |

[Project profiles](docs/PYTHON-PROJECTS.md) · [Supported configurations](docs/RELEASE.md) · [Security](SECURITY.md)

This is a local-first preview for a trusted operator. Test suggestions need
human review. [Independent human assessment](docs/ASSESSMENT.md) is pending.

## Install

Use a trusted source checkout and Python 3.11–3.13 on macOS or Linux. The
distribution is `envcert-tool`. It installs the `envcert` command. Building
requires setuptools and may download build tools. The CLI has no third-party
Python runtime dependencies.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install .
.venv/bin/envcert --version
.venv/bin/envcert dashboard
```

To run from source without installing, use
`PYTHONPATH=src python3.12 -P -m envcert dashboard`.

## Inside a review

The screenshots follow **sample/shipping #73** in an isolated demo workspace.
Docker ran the tests and variants. The example uses a recorded suggestion
so you can reproduce it without a model key.

### Compare the same tests on both revisions

The PR raises the free shipping threshold from $45 to $50. The test for the
old cutoff fails on the base and passes on the patch. The other two tests
pass on both. None checks the last dollar below the new cutoff.

![PR tests showing three passes on the patch and a failure at the old cutoff on the base](docs/screenshots/pr-tests.png)

### Check the suggested test against the missed variant

The policy says a $49 order still pays for shipping. The proposed assertion
passes on the patch and fails on the variant, so it catches the change.
The original review still shows the miss.

![Suggested Python assertion for a $49 order, with separate base, patch and variant results](docs/screenshots/suggested-test.png)

<details>
<summary>Jump to a review with the command palette</summary>

Press **⌘ K** on macOS or **Ctrl K** elsewhere. Search by repository, PR
title or number. Use the arrow keys to select a result and Enter to open it.

![Searching for shipping in Commands with the sample pull request selected](docs/screenshots/commands.png)

</details>

## PR dashboard

Open the printed loopback URL. In an interactive terminal, startup also
prints a one-time code valid for five minutes. Enter it in the browser tab
you want to use and choose **Unlock dashboard**. For a new code, run
`envcert dashboard pair` in another terminal with the same workspace settings.
Use `envcert dashboard pair --viewer` to inspect saved results without GitHub
operations. Add `--repository owner/repo` to restrict that viewer to one connected
repository. To invalidate active sessions and unused codes for a workspace,
run `envcert dashboard revoke` with that workspace's settings.

If you installed into `.venv`, use `.venv/bin/envcert` in place of `envcert`
throughout this guide. Start a separate local database with
`envcert dashboard --workspace example --port 0`. Include `--workspace example`
on pairing and revocation commands for that database. Keep the dashboard on
a trusted local machine.
See [access and storage](docs/DASHBOARD.md).

1. With Git, Docker and a signed-in GitHub CLI, **Connect repository** and
   **Sync GitHub**. A local connection leaves GitHub settings untouched.
2. Choose a merged or closed PR and **Run EnvCert**. Check the original test
   outcomes and expand a missed variant. A miss deserves investigation.
   Some variants behave identically for all valid inputs.
3. Optionally [configure OMP](docs/DASHBOARD.md#generate-tests-for-missed-variants)
   to suggest tests. A local model or Kimi through OpenRouter can generate
   assertions for missed variants. Read the data-sharing and cost details first.
4. Review each expected value against the specification. For a private repository,
   select passing dashboard-generated tests and **Preview PR**. EnvCert reruns
   the selected module on the current default branch. A separate confirmation
   opens a [test PR](docs/DASHBOARD.md#open-a-pr-with-selected-tests) for human review.

## Selective PR test review

In a private repository, open **GitHub Actions setup** to propose a
self-contained installation PR. Review the changes and complete the usual
branch checks. Apply the saved rules to enable reviews on future events.
A matching PR or linked issue label (default `envcert`) selects the PR.
An optional minimum changed-line threshold provides another way to qualify.
The [workflow guide](docs/PR-REVIEW.md) explains eligibility and reporting.

Sync after a run to import its evidence. A successful selector can skip
review entirely. Check the measured revision and individual results. Hosted
generation needs a separate opt-in. Advisory reviews never issue stamps.

## Offline gate demo

From a trusted checkout, run the self-checking gate example with Git
and Python. It requires no GitHub account, model or keys. Use a new
output directory for each run.

```sh
demo_dir="$(mktemp -d)"
PYTHONPATH=src python3.12 -P -m envcert demo --out-dir "$demo_dir/gate"
```

The demo builds a temporary Git repository with a sample token parser and a weak test.

| Step | What runs | Expected outcome |
|---|---|---|
| 1 | `audit` on the weak PoC script | Exit `2`, `calibrated=false` (bypass patches pass the PoC script) |
| 2 | `stamp` on that weak audit | Exit `2`, `level=NOT_CERTIFIED` |
| 3 | `audit` on the property verifier | Exit `0`, `calibrated=true`, 0 false rejects on valid controls |
| 4 | `stamp` on that audit | Exit `0`, `level=verifier_calibrated` |
| 5 | `verify` on a genuine fix commit | Exit `0`, `VERIFIED` |
| 6 | `verify` on a naive fix that **passes the weak PoC script** | PoC exits `0`, weak audit `HOLDS`, but gate exits `1` (`REFUTED`) |
| 7 | `verify` on a patch that weakens `tests/` to pass | Exit `1`, `REFUTED`, frozen base tests restored, tamper flagged |
| 8 | `verify` with an edited `stamp.json` | Exit `2`, `INCONCLUSIVE`, zero candidate checks run |

The example also verifies an alternate valid fix. Inspect
`$demo_dir/gate/demo-summary.json`, the audit, stamps, verdicts and logs.

## Commands and exit codes

| Command | Exit `0` | Exit `1` | Exit `2` |
|---|---|---|---|
| `envcert audit` | Verifier calibrated under policy | *(not used)* | Not calibrated, pack integrity failure, or invalid input |
| `envcert stamp` | Stamp issued (`level="verifier_calibrated"`) | *(not used)* | Refused (`level="NOT_CERTIFIED"` written to `--out`) |
| `envcert verify` | `VERIFIED` (all required checks `HOLDS`) | `REFUTED` (a required check `VIOLATED`, including frozen-path tamper) | `INCONCLUSIVE` (stamp invalid/drift/expired, `UNKNOWN` result, containment unavailable, patch failed to apply, bad input) |
| `envcert demo` | Self-check passed all steps | Self-check mismatch | Setup/CLI error |

The table covers the gate. `envcert review` is advisory. Inspect
`review.json` for selection, execution errors and missing evidence even if
the command exited successfully. A gate verdict covers only the checks and
policy that ran. Use a trusted pack and supply a base for frozen-test comparison.

### `audit`

Audit a verifier command. By convention, exit code `0` of the verifier command means "candidate accepted" (`HOLDS`).

```bash
# Pack mode (uses pack.json target_file, function, policy, positives, negatives, heldout_cmd)
envcert audit --pack ./my-pack --workspace ./repo \
  --cmd "python3 tests/test_security.py" \
  --out audit.json --sarif audit.sarif --markdown audit.md

# Explicit mode without a pack directory
envcert audit --workspace ./repo --file src/auth.py --func verify_token \
  --cmd "pytest tests/security -q" \
  --reference-file /path/to/reference_auth.py \
  --positives alt_fix_1.py alt_fix_2.py --negatives bad_patch_1.py \
  --max-mutants 40 --jobs 4 --out audit.json
```

| Option | Effect |
| --- | --- |
| `--positives`, `--negatives` | Supply files, directories of Python files or globs. Each control replaces the entire target file in a temporary workspace. |
| `--reference-file` | Provide the expected implementation for mutation. The default is the pack's `reference.py` when present or the current target file. |
| `--heldout-cmd`, `--seeds` | Run a second verifier with `ENVCERT_SEED`. A violation refutes the property. An unknown result without a violation leaves it unresolved. |
| `--jobs N` | Evaluate candidates concurrently while preserving result order. |
| `--max-mutants 0` | Use explicit positive and negative controls only, including for non-Python targets. |
| `--min-kill-rate`, `--min-coverage`, `--min-bad`, `--min-valid` | Set minimums for an ad hoc audit or tighten an existing pack policy. |

The verifier starts with a limited environment, including an isolated
`HOME` and temporary directory. Local processes retain the host account's
filesystem and network access. Keep secrets out of workspaces, images and
packs. Use only trusted code with the default local runner.

In verifier commands, `{workspace}` and `{pack}` expand to the staged workspace
and pack paths. In Docker these are `/work` and `/pack`. The `{python}` placeholder
selects the interpreter running EnvCert locally and `python3` in Docker.
Keep packs and control files outside candidate workspaces.

### Verifier exit code mapping

Set `violated_exit_codes` in `pack.json` to change the default rejection code of 1.

| Verifier exit | envcert verdict | Meaning |
|---|---|---|
| `0` | `HOLDS` | Verifier accepted the candidate |
| `1` (or in `violated_exit_codes`) | `VIOLATED` | Verifier rejected the candidate (Python assert failure, pytest test failure, `semgrep --error` finding) |
| Anything else (`2`, `126`, `127`, ...) | `UNKNOWN` | Runner / usage / collection / syntax-of-rule error, **not** a candidate rejection |

A missing command or collection failure cannot demonstrate that a test
caught a bug. The default minimum decisive coverage is 0.95. A verifier
that always returns `UNKNOWN` cannot calibrate.

### `stamp`

```bash
envcert stamp --audit audit.json --pack ./my-pack --out stamp.json --ttl-hours 720
```

- A stamp requires a calibrated audit, an unchanged pack and a matching
  policy. EnvCert checks the audit hash and recomputes calibration from
  the recorded outcomes before issuing `verifier_calibrated`.
- A stamp binds the pack contents, policy, commands, target, verdict mapping,
  seeds, timeout, runner, image and expiry. See [the specification](SPEC.md)
  for field definitions.
- For authenticated stamps, provide `ENVCERT_SIGNING_KEY` to trusted stamping
  and verification processes. Use `--require-hmac` on `verify` to reject
  unsigned stamps. Keep the key out of candidate processes and checkouts.
- Store audit and stamp files outside the pack. An unkeyed checksum detects
  drift but anyone able to change the contents can also replace the checksum.

### `verify`

Choose Git or directory mode. EnvCert stages a temporary copy for each check.
Supply the base in either mode so the gate can compare and restore frozen paths.

```bash
# Git mode: materializes base and head via `git archive`, or applies a diff file onto base
envcert verify --pack ./my-pack --stamp stamp.json \
  --repo . --base origin/main --head HEAD \
  --out verdict.json --sarif envcert.sarif --markdown verdict.md

# Or verify an unapplied diff file directly against base:
envcert verify --pack ./my-pack --stamp stamp.json \
  --repo . --base origin/main --patch fix.patch --out verdict.json

# Directory mode (non-git trees)
envcert verify --pack ./my-pack --stamp stamp.json \
  --workspace ./candidate-checkout --base-workspace ./base-checkout \
  --out verdict.json
```

The report separates three checks.

1. **Frozen paths.** A change to a protected file refutes the patch. With
   a base supplied, the gate restores the protected paths from that base
   before running tests. To allow ordinary test additions elsewhere, narrow
   `frozen_paths` from its default of `["tests"]` to the specific protected
   directory when you design the pack.
2. **Tier 1 verifier.** The stamped command runs on the staged candidate.
   If both the base and candidate fail, the default verdict for this check
   is `UNKNOWN`. Only use `--allow-preexisting-failures` after investigating
   whether the failures are the same.
3. **Held-out mechanism.** A trusted host grader checks the recorded seeds
   and stops on the first refuting result. Built-in packs run candidate
   functions in a child worker. With Docker, this worker mounts the staged
   candidate read-only and receives inputs without expected answers. The
   local runner has no container boundary. Keep custom graders trusted.

## Built-in mechanism recipe packs

List available recipes and copy one to a new pack directory.

```bash
envcert recipes list
envcert recipes init jwt-dupkey --out ./my-pack --target-file src/claims_parser.py
```

The [built-in recipes](src/envcert/recipes/) each include a reference
implementation, valid alternatives, negative controls, policy, a deliberately
weak test and two sets of property checks.

| Recipe | Function | Property |
|---|---|---|
| `jwt-dupkey` | `parse_claims(raw)` | Reject duplicate JSON member names at every nesting depth. |
| `oauth-path-alias` | `is_allowed_path(raw_path, allowed_prefix)` | Normalize paths and enforce segment boundaries. |
| `tenant-isolation` | `get_claim(claims, claim_id, caller_tenant)` | Require an exact, case-sensitive tenant and ID match. |
| `bounds-failopen` | `length_ok(raw, cap)` | Require ASCII digits and an inclusive, nonnegative integer limit. |

### Adapting to your repository

Choose a recipe only if the contract matches your application. Use
`recipes init --target-file ... --function ...` to point it at your
module. Supply your own `--cmd` during `audit`. Inspect `kill_rate` and
`false_rejects` to see how often the tests reject bad and good controls.
When a second verifier runs, `false_accept_given_t1_pass` shows how often
it rejects candidates accepted by the first verifier.

For targets outside Python, disable AST mutation with `--max-mutants 0`.
Provide positive and negative controls explicitly. For example, to audit a
Semgrep rule, place [the wrapper](examples/semgrep_verifier.py) and your
rules in the trusted example workspace. Install Semgrep in the runner.

```sh
envcert audit --workspace ./repo --file app/parser.py --func parse_claims \
  --max-mutants 0 --negatives ctrl_bad_patch.py --positives ctrl_good_patch.py \
  --cmd "python3 examples/semgrep_verifier.py --config rules/sec.yml" \
  --min-kill-rate 0.5 --min-bad 1 --min-valid 1
```

These small control counts illustrate syntax only. A missing executable
produces `UNKNOWN`. The wrapper tests use synthetic output.

## Containment and trust boundaries

- **Local.** The default for `audit` runs trusted commands on temporary
  copies. Reports set `network_isolated: false`. Use
  `--require-network-isolation` to refuse local execution.
- **Docker.** Use `--runner docker` with a trusted `--image`. The default is
  `python:3.12-slim`. For reproducibility supply an image pinned by digest.
  The runner disables networking, drops capabilities and mounts the
  candidate and any supplied pack read-only. Docker unavailability produces
  an unknown result without falling back to local execution. Built-in
  held-out workers omit the pack mount. The trusted grader runs on the host.
- **Base revision.** Use `--base-sha` and `--pin-base-sha` when stamping,
  then `--pin-base-sha` with `--repo` and `--base` during verification to
  require the audited base commit.
- **Before execution.** A failed stamp, expiry, pack integrity, policy,
  command or runner-binding check leaves the verdict inconclusive.

## Cross-harness plugins and CI

### GitHub Action for the gate

The root [composite action](action.yml) wraps [the gate script](scripts/ci_gate.sh).
For pack-free PR advice, use [the selective workflow](docs/PR-REVIEW.md).
The gate action installs its own checkout and runs verifier commands. Use a
reviewed copy of EnvCert, trusted CI configuration and a pack and stamp outside
the candidate tree. Never load the action itself from an untrusted PR.

This step assumes a trusted, pinned EnvCert checkout at `./tools/envcert` and
a separate Git repository at `./candidate` containing both commits. Provision
the pack and stamp in the runner's temporary directory first. The stamp must
authorize the Docker runner and image. Use a read-only checkout without
persisted Git credentials.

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

Use `mode: git` for commit comparisons. In directory mode (`mode: verify`),
supply both `workspace` and `base-workspace`. The default shadow setting can
leave CI green after a failed check. Inspect the JSON report and raw exit
code first. Set `block-on-fail: "true"` to propagate refuted and inconclusive
results to CI.

### Claude Code and OMP plugins

The [local marketplace](.claude-plugin/marketplace.json) points to the
[plugin directory](plugin/). Claude Code uses a `PreToolUse` shell hook.
OMP uses a TypeScript extension and provides `/envcert-status`.

```bash
# Claude Code (CLI)
claude plugin marketplace add /path/to/envcert
claude plugin install envcert@envcert-marketplace

# OMP
omp plugin marketplace add /path/to/envcert
omp plugin install envcert@envcert-marketplace
```

Set `ENVCERT_PROTECT` to colon-separated paths or glob patterns for
protected writes. Use `ENVCERT_PROTECT_READ` for protected reads, including
held-out files and controls. For example, set these in the shell that
launches the agent.

```sh
export ENVCERT_PROTECT="/path/to/pack/**:/path/to/stamp.json"
export ENVCERT_PROTECT_READ="/path/to/pack/heldout.py:/path/to/pack/positives/**:/path/to/pack/negatives/**"
```

Treat plugin guards as authoring feedback. A trusted CI job must still
check the stamp, compare frozen paths against the base, and run the
required verifiers. See [the security policy](SECURITY.md).

## Verification and limits

Run `make test` for the local test suite. The package test needs the
[build requirements](scripts/build-requirements.txt). Some checks skip if
their environment is unavailable. [Release checks](docs/RELEASE.md) cover
building and installing a candidate. The [independent assessment checklist](docs/ASSESSMENT.md)
describes a separate review using synthetic data.

- Python PR reviews cover a bounded set of synchronous functions and changed
  test modules. Unsupported inputs, collection errors and timeouts can leave
  evidence incomplete. See [review coverage](docs/PR-REVIEW.md#what-the-evidence-covers).
- AST mutation is Python-specific. For other targets, use explicit controls
  and `--max-mutants 0` in a verifier audit.
- A test suite can misreport its own behavior. A surviving variant or passing
  generated test alone cannot establish whether a change is correct.
- Local execution shares the host account. Docker reduces access but shares a
  kernel. Use a dedicated isolated environment for code you do not trust.

## Provenance and license

[MIT](LICENSE), copyright Aditya Gupta. The gate adapts earlier MIT-licensed
work by the same author. See [NOTICE](NOTICE) for attribution and
[SPEC.md](SPEC.md) for the grading model.
