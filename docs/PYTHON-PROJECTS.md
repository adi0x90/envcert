# Python project profiles

Use a profile when a historical review needs a package, generated module or
fixture beyond the default Python snapshot. One operator-managed directory
serves multiple repositories. Profiles affect only local dashboard reviews,
their OMP reruns and selected-test PR previews. Hosted Actions and `verify`
keep their existing environments.

## Start with a trusted image

The [example pytest driver](../examples/pr-review/pytest/driver.py) handles
parameterized tests, pytest fixtures, async tests and simple assertions.
From a trusted EnvCert checkout, build it once and start the dashboard.

```sh
docker build -t envcert-history:pytest-v1 examples/pr-review/pytest
profiles="$HOME/.local/share/envcert/projects"
mkdir -p -m 700 "$profiles/example/shop"
printf '%s\n' '{"image":"envcert-history:pytest-v1"}' > "$profiles/example/shop/project.json"
PYTHONPATH=src python3.12 -P -m envcert dashboard --history-projects "$profiles"
```

Replace `example/shop` with the lowercase GitHub owner and repository. Follow
the [dashboard sign-in instructions](DASHBOARD.md), open a closed or merged PR
and check **Project inputs** before running. A missing repository directory
uses the dashboard's default image. A malformed or unreadable profile stops
the run. Restart with the same flag to keep using these profiles.

For additional packages, build a separate trusted image derived from the
pytest image. Install reviewed, pinned dependencies from a trusted wheelhouse
during image preparation. Keep the entry point and JSON protocol. Exclude
credentials, private package indexes and host mounts from the final image.
Use the resulting local image name or ID in the profile. EnvCert never runs
a project installer or build hook on the host.

## Include generated files and test data

For a project that imports `src/shop/_version.py` after a build and reads
`tests/data/orders.json` from its checkout, use this `project.json`.

```json
{
  "image": "envcert-history:pytest-v1",
  "files": ["src/shop/_version.py"],
  "fixtures": ["tests/data/orders.json"]
}
```

- **files** lists local inputs relative to the directory containing
  `project.json`. Put the reviewed build output at
  `example/shop/src/shop/_version.py` in the profile tree. It must be absent
  from both Git revisions. EnvCert uses the same local bytes on both sides.
  Avoid placeholder metadata when version-dependent behavior matters.
- **fixtures** selects existing data under `test/` or `tests/` in the PR head.
  Both the base and the proposed code receive the head's copy. A test PR
  preview checks out no files on the host and reads these fixtures from
  the current default branch commit.
- Only regular UTF-8 files are supported. Data suffixes are `.csv`, `.json`,
  `.jsonl`, `.txt`, `.xml`, `.yaml` and `.yml`. Local inputs can also include
  generated `.py` modules. Local test modules, `conftest.py`, links and
  conflicting tracked paths are rejected. Use exact relative paths without
  globs. The combined limit is 32 entries, 512 KB per file and 2 MB total
  for local inputs. Git fixtures share the 16 MB source snapshot limit.

The profile fingerprint binds the repository name, image reference, local
file contents and selected fixture paths. The report separately records the
actual Docker image ID and Git revisions. Changed or missing inputs block
a later rerun or preview. Restore the profile or run a fresh measurement.
The queued review retains its own input snapshot.

**Use only nonsecret inputs.** The dashboard shows relative names and a
fingerprint. It does not add the supplied file contents to model prompts.
Untrusted code in the container can read staged files and reflect contents
in test output. Keep the profile directory outside candidate checkouts,
writable only by the operator. Inspect setup errors and runtime exceptions
before trusting results. An error never earns assertion credit.

## Check the integration locally

```sh
ENVCERT_TEST_PYTEST_IMAGE=envcert-history:pytest-v1 PYTHONPATH=src:tests \
  python3.12 -m unittest -v test_project_support
```

This exercises a temporary Git project, generated version input, changed JSON
fixture, pytest dependency, variant reruns and a selected-test preview. The
image runs in offline Docker. GitHub and generation are simulated. Omitting
the image variable runs the same suite with a deterministic test double.
