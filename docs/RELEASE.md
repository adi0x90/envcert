# Release candidate guide

EnvCert runs as a local tool for one trusted operator. Use the dashboard for
advisory Python reviews. Keep existing CI, branch policies and code review in
place. A generated assertion can agree with a faulty patch. Check its expected
value against the issue, contract or specification.

## Supported configurations

| Path | Requirements | Boundary |
| --- | --- | --- |
| CLI and local dashboard | Python 3.11–3.13, macOS or Linux, local SQLite storage | Loopback only. Pair each browser tab as an operator or a read-only viewer. Use separate OS accounts for different operators. |
| Sync and history | GitHub.com, authenticated GitHub CLI, Git, local Docker with a trusted preloaded Python image | Sync is read-only. Historical runs compare the original merge base with the recorded PR head. No PR dependency installer runs. |
| Selective Actions | Private repository, Actions allowed, GitHub-hosted Ubuntu runner | A setup PR installs a self-contained runner. Selection starts disabled. Enable rules explicitly. A skipped selector produces no test evidence. |
| Test generation | Optional OMP 19.6.0, approved loopback model or Kimi through OpenRouter for local reviews | Generation is off by default. Hosted inference uses a separate protected GitHub environment. Private prompts require data-sharing approval. |
| Generated test PRs | Private repository, saved dashboard OMP run, original Docker image, Contents and Pull requests write access | Human selection and fresh preview required. Only the selected module is checked against the default branch. Review and run full CI before merging. |

See the [operator guide](DASHBOARD.md) for exact permissions, Docker image,
model flags, costs and approval steps. The [review limits](PR-REVIEW.md#what-the-evidence-covers)
cover unsupported Python features, build inputs and bounded results. For a
trusted dependency image, generated files or test data, use a
[local project profile](PYTHON-PROJECTS.md). There is no background sync or
automatic retry of paid requests.

### Access and backups

[Pairing and roles](DASHBOARD.md#access-and-storage) restrict browser access.
The local server uses Python's [HTTP server](https://docs.python.org/3/library/http.server.html)
and is designed for loopback on one trusted machine. Keep it off shared
networks. A multi-user hosted service would need separate identity, transport,
credential and job isolation controls. See the [OWASP session management
guidance](https://cheatsheetseries.owasp.org/cheatsheets/Session_Management_Cheat_Sheet.html).
Keep the database on a private volume.
For a backup, stop the dashboard after jobs finish and copy the SQLite database
to a protected location. Restore into a separate path with `--db` and verify
saved history before replacing a workspace. Run `envcert dashboard revoke --db PATH`
on the restored copy to invalidate any unexpired pairing codes.

## Build and check a candidate

Use a trusted, clean commit. The first command below creates a local build
environment. Installing the pinned build tools needs access to a trusted
package index or local wheel cache. The application has no runtime Python
package dependencies.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r scripts/build-requirements.txt
make release-check PYTHON="$PWD/.venv/bin/python"
cd "dist/$(git rev-parse HEAD)"
shasum -a 256 -c SHA256SUMS
```

The check runs the suite, exports only committed files, then uses
[PyPA build](https://build.pypa.io/en/stable/how-to/basic-usage.html) to build
a source archive and build its wheel from that archive. It checks the
[license metadata](https://packaging.python.org/en/latest/guides/writing-pyproject-toml/#license-and-license-files),
notices, Python code, dashboard assets and installer templates against the
commit. A fresh virtual environment installs the wheel offline, runs the
self-checking demo and verifies a locked dashboard, pairing and an empty
workspace with inference disabled.
Checksums identify these files. They do not attest to the builder's identity.

The manual **Private release check** workflow runs only from a private
repository's default branch. It uses read-only repository access,
[commit-pinned actions](https://docs.github.com/en/actions/reference/security/secure-use#using-third-party-actions)
and a seven-day candidate artifact. It has no publishing, tagging or signing
step. Keep the staging repository private. Before wider distribution, review package
contents, third-party notices, documentation links, data-handling obligations
and the provenance of build tools. Repeat the checks on the intended release
commit in the target environment.

## Earlier v1 installations

The dashboard recognizes two exact earlier v1 installations by their Git
blobs. Deterministic settings remain available. Earlier workflows lack the
current private-visibility checks. Disable review and hosted OMP before
upgrading. Check for queued or active runs. A new OMP approval is blocked
until the upgrade. The dashboard never overwrites existing files.

From a trusted environment containing the checked wheel, generate the current
installation in a fresh temporary directory. This makes no GitHub requests.

```sh
python -I - <<'PYTHON'
from pathlib import Path
import tempfile
from envcert.dashboard.bundle import files
root = Path(tempfile.mkdtemp(prefix="envcert-upgrade-"))
for name, text in files().items():
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
print(root)
PYTHON
```

Compare the output with the target's two `.github/workflows/envcert-*.yml`
files and `.github/envcert-review/v1/` on a new branch of the private
repository. Include only differences to the exact generated files in an
upgrade PR. Preserve custom files. Resolve unexpected differences with the
owner. Merge through normal branch policies and refresh **GitHub Actions
setup**. Verify the current installation before restoring the selection rules.
Review the data-sharing decision again before enabling OMP. To roll back,
disable both options, revert through the usual review process and leave
review disabled until a compatible upgrade is ready.

## Evidence to check before adoption

1. In a private sandbox, confirm a nonmatching label skips review. Add the
   matching label and verify a new JSON report appears for the correct head.
2. Replay a merged PR with a documented boundary. Inspect which passing
   patch tests miss changed behavior, then review each proposed assertion.
3. Select a subset. Verify the preview rerun and exact diff. Open a test PR
   only after named confirmation. Check its parent, files, full CI and the
   durable dashboard link after restart.
4. Check an unsupported project. Collection errors, runtime exceptions,
   missing fixtures and timeouts must remain visible without catch credit.
   For example, source-only replay cannot supply a build-generated version
   module. Do not infer test quality from an incomplete run.

## Before public distribution

- Confirm the exact candidate and repeat the checks above on the intended
  platforms. Rehearse installation and recovery with the shipped examples.
- Confirm ownership, license notices, provenance references and a working
  confidential reporting route in the [security policy](../SECURITY.md).
  Review the proposed release files separately from private Git history.
- Obtain the [independent human assessment](ASSESSMENT.md) against the
  checked candidate. Resolve findings and record acceptance or documented
  limits. Automated tests and internal reviews do not confer independent
  approval.
- Obtain explicit maintainer approval for distribution. The candidate build
  performs no external publication.
