# EnvCert dashboard

From the trusted EnvCert checkout, start the local app with Python 3.11–3.13.

```sh
PYTHONPATH=src python3.12 -P -m envcert dashboard
```

Open [127.0.0.1:8791](http://127.0.0.1:8791/). The installed command is
`envcert dashboard`. Stop a foreground server with Ctrl+C. Restarting with the same
database restores repositories, settings, PR metadata, revisions and evidence.
The default is `~/.local/share/envcert/dashboard.sqlite3`. Use `--db PATH` for a
separate workspace and `--port NUMBER` for another port.

## Access and storage

Enter the one-time code printed in the interactive server terminal and choose
**Unlock dashboard**. If the server runs in the background, or for another
tab, request a fresh code in a private terminal. Use the same installation
and database options as the running server. Choose one of these commands.

```sh
envcert dashboard pair
envcert dashboard pair --viewer
envcert dashboard pair --viewer --repository owner/repo
```

For a source checkout, substitute `PYTHONPATH=src python3.12 -P -m envcert`
for `envcert`. Keep the code out of URLs, chat, screenshots and logs.

- **Operator** can manage the workspace, use configured services and confirm
  GitHub changes. **Viewer** can only browse saved evidence. A viewer sees
  all connected repositories unless you name one when pairing. Reports can
  include private code, PR metadata and test output.
- Codes expire after five minutes or one use. A paired session requires
  the browser cookie and tab state. It expires after eight hours or a
  server restart. Choose **Workspace settings → Sign out** to end it now. Run
  `envcert dashboard revoke` to end all sessions and invalidate unused
  codes in this database. Jobs already started may still finish.
- For an isolated database, start `envcert dashboard --workspace trial --port 0`.
  Add `--workspace trial` to pair and revoke commands. The storage directory
  is `~/.local/share/envcert/workspaces/trial/`. Names are case-insensitive.
  Alternatively pass the same `--db PATH` throughout. Use a private directory
  with an ordinary single-link database file owned by you, mode `0600`.
  Before opening an older database, stop the prior server, back it up and
  check its ownership and permissions.

Use a trusted local machine. For a read-only review, the operator can pair
a separate browser profile with a repository-scoped viewer code. Use a
separate OS login without access to the operator's terminal, database,
credentials or Docker daemon if another person will use the browser.
For multiple operators, run separate servers under distinct OS accounts
with different ports and their own GitHub, model and Docker permissions.
Workspaces separate saved records. Processes running as you can access
your files and issue pairing codes. Never forward the port, share browser
profiles or put the service behind a public proxy. See the
[security policy](../SECURITY.md).

## Start with an example

With Docker running and `python:3.12-slim` already available, run the shipping demo
once and seed its output. Subsequent starts need only `envcert dashboard`.

```sh
PYTHONPATH=src python3.12 examples/pr-review/demo.py
PYTHONPATH=src python3.12 -P -m envcert dashboard --sample demo-output/pr-review/review.json
```

**Sample workspace → sample/shipping → #73 → Variants** shows the missed $49
boundary. Expand a variant to compare each test with its patch result. Use the
dropdown beside the clock above the counts to switch between the initial
measurement and the replay. The suggested test came from a fixture. Docker
executed both runs. Sample records stay out of **All repositories**.

## Connect and inspect

Open **Commands** or press **⌘ K** on macOS or **Ctrl K** elsewhere. Type a
repository name, PR title or number to jump to a saved review. Use the arrow
keys and Enter to choose a result, or Escape to close. On a review, the menu
also lists available actions and tabs. The same confirmation dialogs apply
whether you use a button or a command.

1. Check `gh auth status` on the machine running EnvCert. **Connect repository**
   accepts `owner/repo` or a GitHub.com URL. EnvCert uses the existing [GitHub CLI](https://cli.github.com/manual/gh_api)
   session to read PRs, issues, labels and [Actions artifacts](https://docs.github.com/en/rest/actions/artifacts).
   No GitHub credential goes into the browser.
2. **Sync GitHub** refreshes the latest 100 updated PRs across open, closed and
   merged states. **Load older PRs** reads another page. A fresh sync restarts
   paging and keeps saved history. **Workspace settings → Reload local data**
   rereads the local database. Sync is manual.
3. Search a title, repository, PR number, issue, label or head revision. Filter
   by state, local eligibility or review history. **Ever reviewed** includes an
   earlier completed review even if the latest result was skipped. **No evidence**
   means no matching report is saved. An unavailable or expired artifact does
   not establish whether a review ran.
   For open PRs, sync also checks up to 100 recent PR workflow runs and looks
   up jobs for up to five successful runs on matching revisions. **Review
   skipped** links to a verified selector-only run. This adds no test report.
4. Pick a PR and a saved run. Compare the measured base and head against today's
   head. **Older revision** warns when the SHAs differ. **Caught by PR tests**
   means a passing patch test failed an assertion on that variant. **Missed by
   PR tests** means the suite still passed. Skips and errors give no catch credit.
   The **Suggested tests** tab shows separate reruns. **Full report** displays
   the advisory report regenerated from JSON in a sandboxed frame.

## Run a historical PR

Open the repository, filter **PR state → Merged** or **Closed**, and open a PR.
Select **Run EnvCert**, check the repository, revision and image, then **Run
locally**. This works with selection disabled and without an Actions installation.
Use **Load older PRs** if the PR predates the synced page. Local reviews leave
GitHub unchanged. OMP runs only when explicitly enabled and requested.

Use Git, a signed-in GitHub CLI with read access to the repository and PRs,
and a running local Docker daemon. The default image, `python:3.12-slim`,
must already be present and uses the [standard library driver](PR-REVIEW.md).
For projects using pytest fixtures, build the optional trusted image from this
EnvCert checkout and start or restart the dashboard with it.

```sh
docker build -t envcert-history:pytest-v1 examples/pr-review/pytest
PYTHONPATH=src python3.12 -P -m envcert dashboard --history-image envcert-history:pytest-v1
```

The build downloads Python packages. It includes pytest, pytest-asyncio,
HTTPX, respx and PyYAML. It never installs packages from the PR. Only the
server operator chooses the image. EnvCert resolves its local ID before each
review. Use an image you trust and a machine suitable for running untrusted
code in containers.

- The runner checks repository identity, PR state and head against GitHub.
  It compares the saved head with the merge base of the PR's recorded base
  and head commits. It excludes later work and any merge-only edits. If the
  PR changed, sync and confirm again. Missing commits can prevent replay.
- Git fetches both commits into a temporary bare repository. By default the
  runner stages regular Python files. For additional dependencies, generated
  modules or test data, configure [project profiles](PYTHON-PROJECTS.md) with
  `--history-projects PATH`. Confirm **Project inputs** before running.
  Changed inputs require a new measurement. No checkout, project installer,
  host test process, GitHub credentials or network access inside the test
  containers. A missing import or an exit before an assertion can make
  results incomplete.
- The same PR tests run against base and head, then against variants of up to
  three changed synchronous functions. Review covers up to ten changed
  test modules. In larger source files the runner mutates the function in
  isolation and restores its module context for execution. Limits are
  1,500 syntax nodes per function, 30,000 per module and 2,000 outcomes
  or 256,000 output bytes per container, whichever comes first.
  A passing patch or surviving variant alone establishes no defect or guarantee.
- Up to five reviews can be outstanding. They run one at a time. You can leave
  the page and use **Review history → Local replays** to find saved results.
  **Commands → Run again** adds a new record. Restarting the server retains completed
  reports but interrupts unsaved jobs. Imports and hosted results stay distinct.
  The PR tests and variants tabs show the original measurements. Check
  **Suggested tests** for any separately replayed follow-up cases.

### Generate tests for missed variants

Install OMP 19.6.0 on the dashboard host. Choose **one** model option below.
Omit both model flags to keep generation off. Configuring the dashboard has
no effect on Actions. Only enable a model on a trusted, single-user host.

#### Kimi via OpenRouter

With `OPENROUTER_API_KEY` already in the server environment, run

```sh
PYTHONPATH=src python3.12 -P -m envcert dashboard \
  --history-image envcert-history:pytest-v1 \
  --history-openrouter-model moonshotai/kimi-k3.2-flash
```

**Run with paid OpenRouter** authorizes one paid request for that review.
Use this only with permission to send excerpts from the repository, PR and
linked issues to OpenRouter and Modal. Treat those excerpts as private.
A check for common credential formats cannot detect every secret.

EnvCert gives OMP a single-use loopback endpoint with a disposable token.
It accepts only the expected tool-free request, removes workstation metadata,
and sends the prompt to [Kimi K3.2 Flash](https://openrouter.ai/moonshotai/kimi-k3.2-flash).
The key stays in the dashboard process. The adapter limits the prompt to 18,000
bytes, requests up to 3,072 output tokens and sets
[OpenRouter routing restrictions](https://openrouter.ai/docs/guides/routing/provider-selection).
It selects Modal, requests zero data retention, denies provider data collection,
disables fallbacks and caps input and output rates at $0.30 and $1.20 per million
tokens respectively. A routing or pricing mismatch may block the run.
Each paid confirmation gets a single-use ID. The dashboard records it in
SQLite before queueing work. Repeating that request after a timeout or
restart cannot queue another charge with the same ID. A fresh confirmation
can incur another charge. Check provider usage before retrying. The dashboard
shows reported cost on successful responses when available.

#### Local model

No API key is needed. Use a dedicated OpenAI-compatible local model without
forwarding or request logging. Keep both services on loopback.

For example, on Apple Silicon with MLX LM installed and the model already
available locally, start the model server in a separate terminal. The
following assumes the model ID resolves to local weights in the MLX environment.

```sh
HF_HUB_OFFLINE=1 mlx_lm.server --host 127.0.0.1 --port 8792 \
  --model mlx-community/Qwen3.5-4B-4bit --temp 0 --max-tokens 640 --prompt-cache-size 0 \
  --chat-template-args '{"enable_thinking":false}' --allowed-origins http://127.0.0.1:8792
```

Start the dashboard with the matching model ID. The configured backend must
accept requests at `http://127.0.0.1:PORT/v1/chat/completions`. Only the
operator can choose the model and port.

```sh
PYTHONPATH=src python3.12 -P -m envcert dashboard \
  --history-image envcert-history:pytest-v1 \
  --history-omp-model mlx-community/Qwen3.5-4B-4bit --history-omp-port 8792
```

#### Run and inspect

- **New review** — Choose **Run EnvCert** and check **Automatically test
  missed variants with OMP** for this run. EnvCert saves the measurement first.
  No model runs if there are no misses.
- **Existing review** — Open a PR with a saved local measurement on the
  current head. Choose **Generate & run tests** and confirm **Run OMP locally**
  or **Run with paid OpenRouter**.
  The dialog identifies the original measurement and number of misses.
  Imports and hosted reports cannot authorize model runs.
- **Results** — Check **Suggested tests** for code, base and
  patch outcomes, and every survivor rerun. **Original measurement** returns
  to the PR-only results. The new report inherits any gaps in the original
  comparison, even when the generated tests catch every miss.
- **Commands → Replay assertions** — On an OMP assertion report, this reruns the
  saved checks separately without calling the model. Each assertion gets its
  own test. The new report links to the source assertions as well as the
  original PR measurement. This also works for earlier grouped assertions.

EnvCert rechecks the PR identity, revisions and local image ID, and regenerates
the exact variant IDs. The tool-free OMP process uses a temporary home without
GitHub credentials. It gets bounded PR and linked issue excerpts, relevant
functions, literal regex patterns referenced by those functions and the missed
diffs. Earlier suggestions are excluded.

When a probe found an integer input that made the patch and a missed variant
disagree, OMP gets that call first. It also gets the observed results for
simple numbers, booleans and `None`. The issue or contract must justify the
expectation. For example, a test for free shipping at $50 can miss a change
that also gives free shipping at $49. If the issue says to charge postage
below $50, the missing check is at $49.

OMP sees calls already covered in the changed test excerpts. If the calls
or a distinguishing input are unavailable, it also sees bounded test excerpts.
Before running new suggestions, EnvCert checks the PR head's test modules
locally for repeated literal assertions. It also filters repeats within the
response before applying the three-test limit. **Test generation** shows how
many it skipped. Skipped assertions earn no credit and trigger no retry.
This is a best-effort check for direct calls. It can miss fixtures, helper
functions and parameterized cases. Replaying saved assertions bypasses this
filter so you can reproduce an earlier run.

OMP writes direct assertions with literal inputs and expected values. EnvCert
retains up to three supported assertions per module-level function and supplies
imports and a separate test function for each. The pilot skips unsupported
statements, setup, fixtures and methods.

**Acceptance checks** cover valid inputs that a changed condition might
reject. If a missed variant changes an `if` condition whose branch directly
raises `argparse.ArgumentTypeError` or `ValueError`, EnvCert asks OMP for an
explicit check such as `assert accepts(parse_count, '7')`. If OMP supplies only
a value comparison, EnvCert reserves one of the three slots for a separate
acceptance check using the first supported comparison's input. This takes
no second model call. Expand **Code and evidence** to see who supplied the
check. Replaying a saved run never adds a new assertion.

Only the acceptance check treats the declared rejection as an assertion
failure. An unrelated exception stays an error. A separate value comparison
can still catch an accepted input that returns the wrong result. Check that
the input is valid under the intended contract before adopting the test.

Each test runs in a fresh offline Docker container with the original image.
A test must pass on the patch before it runs on the base and missed variants.
Count a variant once if any passing patch test fails an assertion on it.
Errors, skips and failures on the patch earn no credit.
A poor proposal is saved as failed or unverified. An invalid response stops
generation and leaves the measurement available to retry. Inspect generated
code and its assumptions before adopting it.

### Open a PR with selected tests

Open **Suggested tests** on a saved dashboard OMP run. Expand **Code and
evidence** to review the exact assertion, original patch result and variant
reruns. A catch demonstrates a difference in behavior. Check the expected
value against the product requirements before proposing a test.

1. Select passing tests individually, choose all, or pick the suggested
   smallest set that covers every recorded catch. Checkboxes start empty.
   The count covers distinct missed variants, so overlapping tests count once.
2. Choose **Preview PR**. EnvCert reads the current default branch from
   GitHub, combines the selected assertions into one new Python test module,
   and runs that module in the original offline Docker image. Preview makes
   no GitHub writes or model calls. It checks the selected tests only.
3. Check the repository, target SHA, branch, PR text, test results and
   diff. **Back to tests** lets you change the selection. A missing test,
   skip, error or failure blocks submission. Preview again after ten minutes,
   a server restart or a change to the target branch.
4. **Open PR in owner/repository** creates one commit on a separate
   `envcert/tests-pr-N` branch and opens a pull request. This can trigger
   repository CI and notifications. Follow the saved PR link for reviews,
   checks and merging. EnvCert never merges a test PR.

The target must be an active private GitHub.com repository. Use a GitHub
CLI account with push access, [Contents write](https://docs.github.com/en/rest/git/refs#create-a-reference)
and [Pull requests write](https://docs.github.com/en/rest/pulls/pulls#create-a-pull-request).
No workflow installation is needed. This path accepts only independent tests
generated by the dashboard for a synced historical PR with the same head.
For grouped assertions, use **Replay assertions** first. Imported files,
Actions artifacts and sample workspaces remain read-only here.

There is one reserved branch and one new file per source PR. EnvCert uses
the shared original test directory under `test/` or `tests/` when possible,
otherwise `tests/`. It never replaces an existing file or updates an existing
branch. If a write is interrupted, repeat the preview with the same selection.
EnvCert can reuse an exact one-commit branch on the same base or link to the
matching open PR. Inspect conflicting or closed PRs in GitHub.
Before recording success EnvCert checks the repository identity and private
visibility again, reads back both PR revisions and verifies the regular test
file's path, mode and contents. A concurrent repository change can leave a
branch or PR on GitHub even when verification fails. Check GitHub first.

## Set up GitHub Actions

For a connected **private** GitHub.com repository, open **GitHub Actions setup**.
This checks the default branch, installation paths, setup PR and GitHub variables.
Connecting, refreshing, syncing and saving a draft never change GitHub. Sample and
local workspaces stay offline. Public repositories are read-only.

1. **Save draft** stores local rules. Enable selection, enter labels such as
   `envcert, regression` and optionally set a minimum number of changed lines.
   An open PR qualifies if a label matches on the PR or a linked same-repository
   issue, **or** additions plus deletions meet a positive threshold. Zero turns
   off the threshold. The preview uses your saved PR metadata. Incomplete data
   can leave eligibility unknown.
2. **Open setup PR** previews the target, branch and files. Type the exact
   repository name to confirm. EnvCert creates a single commit on
   `envcert/setup-v1` with two workflows and the self-contained Python runner
   and Action under `.github/envcert-review/v1/`. There is no EnvCert release
   dependency. No branch gets force-pushed. Opening a PR may trigger the
   repository's other CI.
3. Review the linked PR. **Refresh status** rechecks the branch and PR.
   **Merge setup PR** requires another confirmation and the verified PR head.
   GitHub must report a clean, mergeable PR. Complete any approvals, checks or
   merge queue in GitHub, then refresh. The dashboard never auto-merges.
4. Once the workflow is registered, compare GitHub values with the saved draft.
   **Apply saved settings** previews each write. Confirm the repository to apply
   and read back `ENVCERT_REVIEW`, `ENVCERT_LABELS` and `ENVCERT_MIN_LINES`.
   Future matching events can now consume Actions minutes. Use the same flow
   for changes or to disable selection. Running jobs may finish. **Sync GitHub**
   imports evidence after a run.

The dashboard recognizes the current installation and two exact earlier v1
bundles. It refuses to replace custom files. Follow the [upgrade guide](RELEASE.md#earlier-v1-installations)
if the earlier runner warning appears. It never edits provider secrets or
repository visibility.

### Optional paid OMP generation

The same setup PR includes the [isolated OMP and replay jobs](PR-REVIEW.md#optional-omp-generation).
They start off, even with a pre-existing `ENVCERT_OMP=true`. No second install
is needed. For a repository approved to send code, tests and issue excerpts to
OpenAI, set a provider budget and configure these prerequisites in GitHub.

- Set the repository variable `ENVCERT_MODEL` to an approved `openai/model-id`.
- Protect the `envcert-omp` environment with required reviewers and one
  selected deployment branch rule matching the exact default branch. Keep
  `ENVCERT_OPENAI_API_KEY` **only** in that environment's secrets. If the GitHub
  plan lacks these protections, keep deterministic review. The dashboard needs
  Environments read permission to check protection rules and [secret metadata](https://docs.github.com/en/rest/actions/secrets#get-an-environment-secret).

After merging, **Refresh status → Optional OMP generation → Enable paid OMP**.
Confirm the model and repository separately from applying rules. This records
`ENVCERT_OMP_APPROVAL` bound to the repository ID and model. A different model
requires fresh approval. Pre-existing approvals block new installs. **Disable
OMP** writes `off`. The selection switch applies to both stages. Turning
selection off retains the separate OMP approval. Review environment
protections before approving any generation job.

### Permissions and recovery

Use an authenticated GitHub CLI session with repository access. For a
fine-grained token, allow metadata, Issues and Actions reads, Contents and
Pull requests read/write, [Workflows write](https://docs.github.com/en/rest/git/refs#create-a-reference)
for installation, and [Variables read/write](https://docs.github.com/en/rest/actions/variables)
for configuration. A classic OAuth session needs `repo` and
[`workflow`](https://docs.github.com/en/apps/oauth-apps/building-oauth-apps/scopes-for-oauth-apps).
With just `repo`, a normal file write can work while GitHub rejects the
workflow tree with HTTP 404. The dashboard checks reported scopes before
setup. Prefer a token limited to the target repository. If broader GitHub CLI
access is appropriate, run [`gh auth refresh -h github.com -s workflow`](https://cli.github.com/manual/gh_auth_refresh),
approve it on GitHub, then use **Refresh status** and retry. This expands
the current login's scope across repositories. Never send a token in chat.
[Reading repository Actions policy](https://docs.github.com/en/rest/actions/permissions#get-github-actions-permissions-for-a-repository)
needs Administration read. Missing policy access is shown separately.
Organization approval, SSO and allowed Actions policies still apply. Never
paste a token into the dashboard.

- If the PR request fails, refresh. EnvCert reuses a matching branch and
  recognizes an open PR. It refuses changes on a modified setup branch,
  ambiguous repository identity or truncated tree. If a pre-existing
  `ENVCERT_REVIEW` would enable selection on merge, first override it to
  `false` in GitHub. Check for other workflows sharing these variable names.
- Previews cover the saved draft, GitHub state and expected files. Changed
  data requires a fresh confirmation. GitHub variable writes are separate
  requests. EnvCert pauses active selection before changing rules and enables
  it last. After a partial failure, refresh, review the remaining differences
  and retry. Avoid simultaneous edits from GitHub during an apply.
- The server uses the operator's local CLI identity and checks the paired
  role, browser origin, confirmation and preview for GitHub writes. Sign out
  when finished.

## Import and reconcile

- Choose **Import review** in a repository and select a runner-produced
  `review.json`. To use files without GitHub, choose **Local imports only** when
  connecting a separate workspace. Its current GitHub eligibility is unknown.
  Local imports are user-provided evidence, never proof of a GitHub run.
- Use the [local runner](PR-REVIEW.md#local-command-sequence) for new evidence.
  Include `"repository": "owner/repo"` in PR metadata to scope the file. A
  connected GitHub workspace requires a synced PR. Legacy unqualified files
  must match exactly one connected PR number and current head. For older
  revisions use repository-qualified JSON or a matching GitHub artifact.
- Sync checks the latest 100 repository artifacts and considers up to 20 new
  EnvCert downloads per request. It checks repository identity, workflow path,
  event type, PR number, run and stage. It uses the report's measured commits,
  since a workflow event SHA can belong to the default branch. An attempt and
  stage are distinct records. Identical imports are idempotent. See sync notices
  for gaps and import older files manually. JSON files and ZIPs are limited to
  8 MiB. Only the top-level `review.json` is read. Imported HTML never runs.
