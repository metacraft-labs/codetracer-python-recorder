# `codetracer-python-recorder` Release Operations

This note supplements the release checklist with details about the automated workflow
and the Trusted Publishing setup.

## GitHub Actions workflow

- Workflow file: `.github/workflows/recorder-release.yml`.
- Triggers:
  - `workflow_dispatch` – run the verify and build jobs without creating a tag.
    Artefacts are produced; nothing is published unless `publish_testpypi` is set,
    and then only to TestPyPI. PyPI is never published from a dispatch.
  - `push` to tags matching `recorder-v*`.
- Job sequence:
  1. `verify` (ubuntu) – prepares the dev environment via Nix, runs `just test`,
     and confirms Python/Rust version parity.
  2. `build` matrix (linux-x86_64, linux-aarch64, macos-universal2, windows-amd64) –
     uses maturin to build wheels (and the sdist on linux-x86_64) and uploads artefacts.
  3. `publish-testpypi` – aggregates artefacts, performs a Linux smoke install using
     `scripts/select_recorder_artifact.py`, then publishes to TestPyPI.
  4. `publish-pypi` – runs for tag pushes once `publish-testpypi` has passed, in the
     `pypi-production` environment, reusing artefacts from earlier jobs.

## Trusted Publishing configuration

- TestPyPI and PyPI were configured with `metacraft-labs/cpr-main` as the Trusted
  Publisher. **To be confirmed:** the repository is now
  `metacraft-labs/codetracer-python-recorder`, and PyPI matches the repository name in
  the OIDC token, so the publisher entries may need the new name before a release
  can publish.
- The workflow requests OIDC tokens automatically; no API tokens are stored in secrets.
- GitHub environments:
  - `testpypi` – no approval required; used to track audit logs and enforce environment
    level variables if needed.
  - `pypi-production` – the environment `publish-pypi` runs in; its protection rules
    are set in the repository's environment settings.

## Maintainer checklist highlights

1. **Before dispatching the workflow**
   - Update version numbers in `pyproject.toml` and `Cargo.toml`.
   - Append a section to `codetracer-python-recorder/CHANGELOG.md`.
   - Ensure `python3 scripts/check_recorder_version.py` succeeds.
   - Optionally run `just smoke-wheel` locally.

2. **Running the workflow**
   - For dry runs (no tagging yet) use `workflow_dispatch` targeting the release branch.
   - For real releases, push the annotated tag (`recorder-vX.Y.Z`). The workflow validates
     the tag against the pyproject version.

3. **Approvals**
   - Watch the `publish-testpypi` job; ensure the smoke install step passes.
   - When the `pypi-production` deployment waits for approval, approve it with a note
     referencing the TestPyPI run result.

4. **Post-release**
   - Install from PyPI on Linux/macOS/Windows for Python 3.12 and 3.13
     (`pip install codetracer-python-recorder && python -m codetracer_python_recorder --help`).
   - Publish GitHub release notes that link back to the changelog entry.
   - Close the release tracker issue once validation is complete.

## Fallback procedure

If the workflow cannot obtain an OIDC token (e.g., PyPI incidents):

1. Temporarily disable the Trusted Publishing requirement in PyPI/TestPyPI.
2. Configure a scoped API token as an environment secret and rerun the failed publish job.
3. Re-enable Trusted Publishing immediately after resolving the incident.
4. Document the incident in the release tracker issue.
