# Selective Python PR test review

**Would the tests in this PR catch a slightly different fix?** EnvCert runs the
same PR tests on the merge base, the patch and nearby code variants. It can ask
OMP to write a missing test, then measure what the proposed test catches. No pack
is required. Reviewers decide which expectations follow from the issue or contract.

Use the [local dashboard](DASHBOARD.md) to connect repositories, configure
selection and inspect PR history. The runner below produces the evidence
shown in each review.

## Try it offline

From this trusted checkout, use Python 3.11+, Git and a running Docker daemon.
Pull the image once if needed. The demo itself makes no network or model calls.

```sh
docker pull python:3.12-slim
PYTHONPATH=src python3.12 examples/pr-review/demo.py
```

Import the two runs with `PYTHONPATH=src python3.12 -P -m envcert dashboard --sample demo-output/pr-review/review.json`
or open `demo-output/pr-review/review.html` in a browser. The same directory has
`summary.md` and `review.json`. The demo creates two real commits in a temporary
repository. It checks a skip, the exact 15-line threshold, then a linked issue
label. The issue says orders of at least $50 ship free.

| Case | Old cutoff $45 | Patch $50 | Variant $49 |
| --- | --- | --- | --- |
| Charge at $45 | Fail | Pass | Pass |
| Free at $50 and $72 | Pass | Pass | Pass |
| Suggested test charging at $49 | Fail | Pass | Fail |

The first three tests catch five of six variants. The last case catches the
survivor. The suggestion comes from [a recorded fixture](../examples/pr-review/response.json).
Every comparison runs in Docker. The demo also checks collection and setup errors,
skips, read-only code, non-root execution, no IPv4 route and absence of token variables.

## Turn on GitHub Actions

For a private target repository, use [GitHub Actions setup in the dashboard](DASHBOARD.md#set-up-github-actions).
It installs the runner and lets you manage selection and [optional OMP approval](DASHBOARD.md#optional-paid-omp-generation)
directly. The manual steps below cover the source workflow, which uses the
original `ENVCERT_OMP` switch instead of model-specific dashboard approval.
Both current workflows require GitHub to report a private repository before
any selection, review or inference job runs. Public repositories support
read-only history and local reviews. [Project profiles](PYTHON-PROJECTS.md)
apply to local dashboard runs only.

1. Adopt [pr-review.yml](../.github/workflows/pr-review.yml),
   [review-one.yml](../.github/workflows/review-one.yml), the [review action](../.github/actions/review/action.yml)
   and `src/envcert/` on the repository's **trusted default branch**. Keep these paths together.
   The root `action.yml` continues to serve audit and verify. Use standard GitHub-hosted Ubuntu runners.
2. Set repository variable `ENVCERT_REVIEW=true` under **Settings → Secrets and variables → Actions → Variables**.
   Leave OMP off for the first run. Create the label `envcert` and apply it to a PR or a linked issue.
3. In **Actions → EnvCert PR test review**, read the job summary and follow its artifact link.
   Extract `envcert-pr-N` and open `review.html` locally. A second artifact, `envcert-pr-N-replay`,
   adds the OMP results when enabled. Reports expire after seven days. No web server, PR comment,
   commit, automatic merge or write scope is needed. Keep this workflow advisory.

| Repository variable | Default | Effect |
| --- | --- | --- |
| `ENVCERT_REVIEW` | off | Only `true` starts the metadata job. |
| `ENVCERT_LABELS` | `envcert` | Comma-separated exact names, case-insensitive, e.g. `envcert,needs regression`. |
| `ENVCERT_MIN_LINES` | `0` | A positive integer also selects a PR when additions + deletions across **all** files reach that value. A replaced line counts twice. |
| `ENVCERT_OMP` | off | Only `true` allows generation for selected same-repository PRs with a supported target and a gap. |
| `ENVCERT_MODEL` | unset | Explicit OMP model identifier, e.g. `openai/gpt-5-mini`. |

The threshold is an **OR** rule. A large documentation diff can qualify, but a
change with no supported Python function cannot start OMP. Leave it at zero for
label-only control. Unselected updates use only the metadata job after opt-in.

The selector checks open PRs on open, reopen, edit, new commits, ready-for-review
and matching label changes. On a matching issue label addition or removal it
resolves open PRs through [GitHub's issue links](https://docs.github.com/en/graphql/reference/issues)
and rechecks each PR's [current closing references](https://docs.github.com/en/graphql/reference/pulls).
Use a manual Development link or a recognized closing reference such as `Fixes #42`
to a same-repository issue. An ordinary mention is insufficient. An issue with no
PR is skipped. Its label is picked up on a later linked PR event. After changing
a manual link, edit or relabel the PR if GitHub emitted no PR event. Removing a
label stops selection unless another rule matches. A run already in progress
may finish. Eligibility is checked again before fetching and replaying. More than
20 linked items or 100 labels on one item stops selection with an error.

## Optional OMP generation

**This sends code and issue excerpts to a provider and can incur charges.**
First create the `envcert-omp` environment in repository Settings. Restrict it to
the trusted default branch and configure required reviewers for per-run approval.
Place `ENVCERT_OPENAI_API_KEY` **only** in that environment's secrets. Configure
provider spending limits. Set the repository variables `ENVCERT_MODEL` and
`ENVCERT_OMP=true` only after approving the data flow and cost. A label, a fork
or the line count alone cannot enable payment. Fork PRs receive deterministic
review only. Disable generation by turning off `ENVCERT_OMP`.

The trusted inference job checks the Linux binary against the [OMP 19.6.0
release](https://github.com/can1357/oh-my-pi/releases/tag/v19.6.0) digest. It sees
a bounded JSON prompt containing the PR title and description, linked issues,
matching contract text, changed functions, tests and gaps. Treat job outputs,
logs and artifacts as repository-sensitive. The model receives no GitHub token.
The current runner checks for common credential formats before writing
generation context and again before inference. It supplies PR data to OMP
over stdin. This heuristic can miss credentials and proprietary content.
Review data-sharing permissions before enabling any external inference.
OMP runs in a fresh directory with a temporary home, minimal environment,
`-p --mode=text --no-tools --no-session`, context and extensions disabled, and
a time limit. The interactive plugin in `plugin/` is a guard for authoring
sessions. The [Python adapter](../src/envcert/review/omp.py) handles this orchestration.

Up to three JSON suggestions are accepted. Another fresh runner rechecks
eligibility and commit IDs, recomputes the baseline, and runs each suggestion
on the patch first. A passing case is tried on base and any surviving or unscored
variants. `confirmed` means it exposed an assertion difference. Check its rationale
even then. `failed` means a patch assertion failed, which may identify a bad fix
or a bad expectation. Other cases are `unverified`. Missing OMP, invalid JSON,
missing model/key or a CLI error returns exit 2 with an error record. The original
deterministic artifact remains available if setup or inference fails.

### Local command sequence

Use a trusted checkout or installed CLI outside the candidate repository.
`pr.json` uses full Git commit IDs for the merge base and head. The fixture
builder in [demo.py](../examples/pr-review/demo.py) shows the metadata shape.

```json
{
  "number": 73, "title": "Update shipping", "body": "Fixes #42",
  "base": "<full merge-base SHA>", "head": "<full PR SHA>",
  "labels": [], "additions": 14, "deletions": 1,
  "issues": [{"number": 42, "title": "Cutoff", "body": "Free at $50", "labels": ["envcert"]}]
}
```

```sh
export PYTHONPATH="$PWD/src"
python3.12 -P -m envcert review --metadata pr.json --repo /path/to/git-store \
  --out-dir report --context-out context.json

# Only if context.json was produced. This uses the recorded shipping response.
python3.12 -P -m envcert.review.omp context.json \
  --fixture examples/pr-review/response.json --out proposals.json

python3.12 -P -m envcert review --metadata pr.json --repo /path/to/git-store \
  --out-dir replay --proposals proposals.json
```

For real generation, run the middle command on a separate trusted host with
[OMP installed](https://github.com/can1357/oh-my-pi#install), an approved
`OPENAI_API_KEY` and `--model openai/gpt-5-mini` in place of `--fixture …`.
Transfer only context and response JSON between stages. A skipped review or one
with no actionable target produces no generation context. Keep that file out of
the artifact directory. `review` exits 0 for advisory findings or a skip and 2
for input, runner or agent failures. Consult `status` for partial measurements.

## What the evidence covers

- GitHub metadata uses read-only scopes. The workflow and local action come
  from the trusted repository. [Privileged triggers](https://docs.github.com/en/actions/reference/security/secure-use)
  must never check out or import the PR on the host. The fetch step uses a
  bare Git store without persisted authentication. EnvCert reads regular UTF-8
  Python blobs by object ID. It rejects Python symlinks, stages no Git metadata
  or dependency installers, and passes paths as data. It mounts only the staged
  Python snapshot read-only in a non-root, network-disabled Docker container
  with dropped capabilities and time, memory and process limits. There is no
  local fallback. The agent key is absent from both execution jobs.
- Only changed test modules named `test_*.py`, `*_test.py`, `test.py` or `tests.py`
  run. The PR copies of these modules and Python helpers under `test/` or
  `tests/` replace their base counterparts on both sides. All tests in selected
  files run, including existing cases. The driver supports stdlib `unittest`
  and simple no-argument `test_*` functions with assertions. No pytest fixtures,
  plugins, non-Python data files or custom build steps. Root and `src/` are on
  the import path. Use a trusted prebuilt `--image` for local dependencies.
- The pilot compares synchronous functions and direct methods by AST. It
  reviews up to three changed targets, ten test modules and six variants per
  target by default. Large modules are reconstructed around a mutated function.
  Mutation skips functions above 1,500 AST nodes and modules above 30,000.
  Test output is limited to 2,000 outcomes and 256,000 bytes per container. Snapshot
  caps are 5,000 Python files, 512 KB per file and 16 MB total. Unsupported
  changes, truncation, missing tests and collection errors require human review.
- A variant is killed by an assertion that passed on the patch. A clean pass
  on both is a survivor. Skips, missing results, setup errors and timeouts
  give no kill credit. With no tests, variants start unscored. For single-argument
  functions, bounded integer probes look for return differences near literals.
  A witness may be outside the valid domain. Absence of one proves nothing.
  `equivalent` is limited to matching compiled code ignoring source locations
  on the host Python version. The report records any other uncertainty.
- Reuse trusted contract text via repeatable `--pack /path/to/pack` or an
  approved `.github/envcert-contracts/<name>/pack.json` on the default branch.
  Only `name`, `target_file`, `function` and `contract` are needed. Exact file
  and function matches supply context. Pack commands never run. Keep held-out
  files, secrets and private controls outside the candidate repository.
- Tests and model output are untrusted and can misreport results. No check
  here establishes correctness. `envcert verify` still restores frozen base
  tests, rejects frozen-path changes and uses its own stamped checks.

## Validation boundaries

The shipping example exercises Git, Docker, mutation, probing, proposal replay,
HTML, JSON and Markdown locally. For a separate macOS integration check with
Homebrew OMP, run `PYTHONPATH=src python3.12 examples/pr-review/omp_smoke.py`.
It runs the installed CLI under `sandbox-exec` with a dummy key, temporary
settings, access to user homes denied and network access limited to a loopback
mock Responses endpoint. It checks the requested model, empty tool list and
the parsed fixture. This tests the CLI protocol without assessing a model.

The offline suite supplies synthetic GitHub metadata. Workflow linting and a
local shell exercise do not establish live event delivery, repository
permissions, environment approvals, artifact upload or provider behavior.
