# Try EnvCert

Choose the **dashboard** to review the tests in a Python PR. Choose the
**gate** to evaluate a verifier against known controls and check patches
under a calibrated policy. Both examples use synthetic data. You need a
trusted source checkout, Git and Python 3.12. No account or model key is
required.

## See a missing test in the dashboard

Start Docker and make sure `python:3.12-slim` is available locally. If needed,
`docker pull python:3.12-slim` downloads the image. Run these commands from
the checkout in an interactive terminal.

```sh
work="$(mktemp -d)"
PYTHONPATH=src python3.12 examples/pr-review/demo.py "$work/review"
PYTHONPATH=src python3.12 -P -m envcert dashboard \
  --db "$work/example.sqlite3" --port 0 --sample "$work/review/review.json"
```

1. Open the printed loopback URL, enter the one-time code and select
   **Unlock dashboard**.
   The sample has its own database and an automatically chosen port.
2. Open **Sample workspace → sample/shipping → #73 → Variants**.
   The requirement says orders of $50 or more ship free. The PR tests
   check $45, $50 and $72. Five variants fail those tests. One passes.
3. Expand the missed variant. Its $49 cutoff grants free shipping one
   dollar too early. Open **Suggested tests** to see a case charging for a
   $49 order. That case passes on the patch and fails on the variant.
   The example uses a recorded suggestion and real Docker runs.
4. Open **Full report** to inspect the evidence. Stop the server with
   Ctrl+C. The original reports remain in `$work/review`.

For a new code, use the same database path in another terminal.
The shell variable `work` belongs to the first terminal. Substitute the
actual path below.

```sh
PYTHONPATH=src python3.12 -P -m envcert dashboard pair --db /path/to/example.sqlite3
```

## Review a real PR

Start [the dashboard](DASHBOARD.md) with your regular workspace. Connect
a repository using an authorized GitHub CLI account, sync and choose a
merged or closed PR. **Run EnvCert** fetches the revisions and runs the
changed Python test modules in Docker. You can leave Actions and OMP off.

Check for setup or collection errors before counting misses. If the project
needs pytest fixtures, generated modules or data files, configure a
[trusted project profile](PYTHON-PROJECTS.md) and start the server with
`--history-projects PATH`. Check every proposed assertion
against the issue or contract before [opening a test PR](DASHBOARD.md#open-a-pr-with-selected-tests).
Only private GitHub repositories support dashboard writes.

## Try the gate independently

The sample gate runs trusted example code locally. It requires no Docker
daemon. From the checkout, create a fresh output directory.

```sh
work="$(mktemp -d)"
PYTHONPATH=src python3.12 -P -m envcert demo --out-dir "$work/gate"
```

Look at `$work/gate/demo-summary.json`. A weak verifier accepts a bad
patch and fails calibration. A stronger verifier passes the configured
thresholds and earns a stamp. The gate then checks several commits against
that stamp. Repeat one check against the sample repository.

```sh
PYTHONPATH=src python3.12 -P -m envcert verify \
  --pack "$work/gate/pack" --stamp "$work/gate/stamp.json" \
  --repo "$work/gate/sample-repo" --base main --head fix-good \
  --out "$work/check.json"
```

Expect `VERIFIED` and exit 0. Changing the head to `fix-naive` gives
`REFUTED` and exit 1. Exit 2 means `INCONCLUSIVE`. Inspect the missing
evidence before relying on the result.

For your own project, read the [command reference](../README.md#commands-and-exit-codes),
[grading specification](../SPEC.md) and [trust boundaries](../SECURITY.md).
