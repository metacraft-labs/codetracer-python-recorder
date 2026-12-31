# `codetracer-python-recorder` Release Operations

This note supplements the release checklist with details about the automated workflow
and the Trusted Publishing setup.

## GitHub Actions workflow

- Workflow file: `.github/workflows/recorder-release.yml`.
- Triggers:
  - `workflow_dispatch` – run the verify, build and check jobs without creating a tag.
    Artefacts are produced; nothing is published unless `publish_testpypi` is set
    on a dispatch from `stable`, and then only to TestPyPI. PyPI is never published
    from a dispatch.
  - `push` to tags matching `recorder-v*`. `verify` refuses a tag whose commit is not
    on `stable`, the release branch.
- Job sequence:
  1. `verify` – checks that a tagged commit is on `stable`, prepares the dev
     environment via Nix, runs `just test`, and confirms Python/Rust version parity.
  2. `build` matrix – the platforms of 0.3.0 on PyPI: linux-x86_64; linux-aarch64,
     cross-built on the x64 runners with `maturin --zig` (no Linux ARM64 runner is
     registered); macos-aarch64 and macos-x86_64, both on an ARM Mac; windows-amd64.
     Each CPython 3.12 and 3.13. No sdist (it cannot build on its own). Every leg
     that can run its own wheels installs each in a fresh virtual environment and
     records a script with `--out-dir` (`scripts/smoke_recorder_wheel.py`). Every leg
     records a SHA256 manifest of its files and uploads it apart from them
     (`scripts/release_manifest.py`).
  3. `check-wheels` – requires exactly the ten release wheels at the pyproject
     version, and for a tag that the tag names that version
     (`scripts/check_release_wheels.py`).
  4. `released-codetracer` – records with the CodeTracer release the recorder is
     published together with (`CODETRACER_RELEASE`), in a fresh Ubuntu 24.04
     container, with 0.3.0 as the negative control.
  5. `publish-testpypi` – compares the downloaded files with the build legs'
     manifests, checks them again and publishes them to TestPyPI.
  6. `publish-pypi` – runs for tag pushes once `publish-testpypi` has passed, in the
     `pypi-production` environment, compares the downloaded files with the manifests,
     checks them again, attests them
     and publishes them with PEP 740 attestations.
- What protects the publishing token: only the two publish jobs can mint it (their own
  `id-token: write`; the workflow's default is `contents: read`), they run on ephemeral
  runners, every action
  they use is pinned by commit, and they download the build's artefacts and build
  nothing. The third-party code `released-codetracer` runs (CodeTracer's .deb, pip
  packages) is held in its throw-away container on an ephemeral runner.

- Where the wheels are built: every build leg names a machine that is used for that
  one job only. The Linux and Windows legs run on our own guests, made for the job and
  deleted after it; their label `ephemeral` asks for such a guest. The two macOS legs run
  on GitHub's hosted Apple Silicon runner `macos-26`, a new virtual machine for each job.
  That is a temporary exception to building on our own runners; its owner is CodeTracer
  release engineering, and the follow-up is codetracer-pm
  `issues/2026-12-31-build-the-macos-release-wheels-on-our-own-single-use-macs-again.md`.
  `tests/test_release_workflow.py` fails when a job of the workflow, or a leg of its build
  matrix, does not name such a machine.
- What is checked in the wheels: `scripts/check_release_wheels.py` reads the files' names
  only. `scripts/check_wheel_binaries.py` reads the library inside each macOS and Linux
  wheel, on the leg that built it. On macOS it checks the processor, that the minimum macOS
  version is not higher than the wheel's name says (11.0 for arm64, 10.12 for x86_64), and
  that no function is missing from it except Python's own. On Linux it checks the
  processor only, and that is all that is checked of the library of linux-aarch64, which
  cannot run its own wheel.
- When GitHub retires `macos-26`, change the label in the workflow and in the test
  together, and start a build-only run.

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
