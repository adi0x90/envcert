# Security policy

## Report a concern privately

Use the repository's **Security → Report a vulnerability** option when
available. For a private evaluation, use the confidential channel agreed
with the maintainer. If neither channel is available, request a private
contact method without including any technical details in a public post.

Include the EnvCert version or commit, platform, feature, expected behavior,
observed behavior and impact. A small synthetic example or a redacted test
result is useful. Omit live credentials, pairing codes, session data,
private repository contents, databases and complete logs. Keep the report
private while the maintainer assesses it.

## Deployment boundary

- Use a trusted local computer and a separate OS account for each operator.
  Keep the dashboard on loopback. Do not expose it through a tunnel, shared
  reverse proxy or public server.
- Pair only browsers you trust. A viewer can read saved evidence, which
  may contain private source and issue excerpts. Use an operator session
  only when needed. Choose **Workspace settings → Sign out** when finished. If a code is exposed,
  run `envcert dashboard revoke` with the affected `--workspace` or `--db`
  option. This invalidates sessions and unused codes in that workspace.
- Separate workspaces keep application records apart. Processes that share
  an OS account can still access that account's files and credentials.
  Protect the terminal, database, reports, backups and Docker daemon.
- Use the least GitHub access appropriate for the task. Read access is
  sufficient for history. Review the target repository and exact changes
  before every write. A PR may trigger other workflows and notifications.
  See [GitHub permissions](docs/DASHBOARD.md#set-up-github-actions).

## Execution and data handling

- Review from a trusted EnvCert installation. Use only operator-approved
  images, project inputs and workflow code. The advisory runner executes
  candidate code in Docker with restricted resources and networking.
  For stronger separation, use a dedicated disposable machine.
- Keep OMP off unless the repository owner permits the proposed data flow.
  A provider can receive code, tests, issue excerpts and variant changes.
  Check provider policies, spending controls and model selection.
  Credential-pattern checks can miss sensitive content. Never paste a
  provider key into the dashboard.
- Treat generated tests as proposals. Review their expected values and run
  the full project suite before merging. A clean advisory result covers the
  tested revisions and variants only.
- The calibration CLI runs trusted commands locally by default. Even with
  Docker, custom held-out grader code can run on the host. Keep graders,
  packs, signing keys and CI configuration under trusted control. Supply a
  base for frozen-test comparisons. See [containment](README.md#containment-and-trust-boundaries).

## Release checks

The [release guide](docs/RELEASE.md) and [independent assessment
checklist](docs/ASSESSMENT.md) describe the evidence needed for a candidate.
Confirm the affected version against the exact commit or package digest.
