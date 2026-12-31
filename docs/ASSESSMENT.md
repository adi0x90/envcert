# Independent release assessment

**Status — pending independent human review.** This checklist records what
to verify. It contains no audit result or approval.

A reviewer independent of the implementation should receive a clean source
snapshot, release wheel, source archive, checksums and the claimed support
matrix through an approved private channel. Confirm the candidate revision
and file hashes separately with the maintainer. Use a disposable local OS
account with no GitHub login, provider credentials or prior dashboard data.
Use only the shipped synthetic examples. Keep artifacts and results local.
Keep the terminal private and exclude pairing codes from the evidence.

## Reproduce the candidate

1. Record the source commit, artifact digests, OS, Python, Git, Docker and
   image ID. Verify `SHA256SUMS` in the artifact directory. Review the file
   list for unexpected local data, credentials, logs and third-party material.
2. With Python 3.12 and the trusted image `python:3.12-slim` already present,
   run the following from the source snapshot. Set `CANDIDATE` to the
   absolute path of the directory containing exactly one candidate wheel.

```sh
work="$(mktemp -d)"
python3.12 -m venv "$work/venv"
"$work/venv/bin/python" -m pip install --no-index --no-deps "$CANDIDATE"/*.whl
"$work/venv/bin/envcert" --version
"$work/venv/bin/envcert" demo --out-dir "$work/gate"
"$work/venv/bin/python" -I examples/pr-review/demo.py "$work/review"
"$work/venv/bin/envcert" dashboard --port 0 --db "$work/a.sqlite3" \
  --sample "$work/review/review.json"
```

3. Run the [source tests and packaging checks](RELEASE.md#build-and-check-a-candidate)
   separately on the same revision in a clean Git checkout. If only a source
   snapshot was supplied, record this step as untested. Provision tools from an
   approved cache if offline. Record each skipped test and the reason. Missing
   tools or unavailable infrastructure count as untested.

## Review controls and evidence

| Check | Expected observation |
| --- | --- |
| Browser access | Before pairing, private evidence is unavailable. Pair with the terminal code. Choose **Workspace settings → Sign out** or restart the dashboard. Confirm a new code is needed. |
| Commands and evidence | Open **Commands** with ⌘ K or Ctrl K. Search for the sample PR, open it with Enter, and inspect the highlighted variant diff and suggested Python test. Check that Escape dismisses the menu and viewer sessions offer no actions that change the workspace. |
| Roles and storage | In a second terminal use the same executable and actual database path with `dashboard pair --viewer --db PATH`. Check saved evidence only. Revoke the workspace sessions. A fresh server using `b.sqlite3` starts empty. Reopen `a.sqlite3` to confirm persistence. |
| Advisory review | In the [shipping example](GETTING-STARTED.md#see-a-missing-test-in-the-dashboard), the original suite misses one of six variants. The recorded suggestion catches it on rerun. The original measurement stays distinct. |
| Gate | The weak verifier fails calibration. The alternate valid fix passes. The weakened-test patch is refuted. An edited stamp is inconclusive. Inspect `demo-summary.json`. |
| Execution | Inspect the runner and fixture checks for network restrictions, read-only inputs, non-root execution, setup errors and missing credentials. Confirm the documented limits for local and Docker graders. |
| GitHub and model controls | Review the offline GitHub and OMP tests for explicit approval, repository identity, revision binding, duplicate prevention, partial failures and excluded credentials. Record provider and remote behavior as simulated. |
| Distribution | Compare packaged dashboard assets and installer templates with the source. Check license and provenance notices. Confirm the private reporting channel with the maintainer before distribution. |

## Decision record

Return a private record with reviewer name and independence, date, exact
revision and digests, checks performed, evidence references, exceptions,
remaining risks and disposition for each finding. Record **pass**, **fail**
or **untested** per row. A check that needs real GitHub or paid provider
access requires a separate authorized environment. Keep the release on hold
for unresolved access, data-handling, isolation or package-integrity failures.
Recheck fixes on the replacement candidate before signing off.
