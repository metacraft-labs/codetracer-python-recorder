# `codetracer-python-recorder` PyPI Release Checklist

1. **Plan the release**
   - Confirm target version and ensure the changelog/release notes cover all user-visible changes.
   - Review open issues for blockers and verify CI is green on `main`.
2. **Update metadata**
   - Bump the version in both `codetracer-python-recorder/pyproject.toml` and `codetracer-python-recorder/Cargo.toml`.
   - Run `python scripts/check_recorder_version.py` to confirm parity.
   - Regenerate or update documentation if required (`README.md`, API docs).
   - Add a changelog entry in `codetracer-python-recorder/CHANGELOG.md` summarising the release.
3. **Validate locally**
   - Execute `just venv dev test` on the interpreter `.python-version` declares, then
     `UV_PYTHON=3.13 just venv dev check-python 3.13 test` for each other supported
     interpreter (`UV_PYTHON` must cover the whole session: a `-p` given to one `uv`
     command is dropped by the next `uv run`).
   - Build the wheels (`just build`; no sdist is published, since it cannot build on its own) and check them: `python3 scripts/check_release_wheels.py --wheel-dir <dir with every leg's wheels>` requires exactly the ten release wheels, and `python3 scripts/smoke_recorder_wheel.py --wheel-dir <dir> python3.12 python3.13` installs each wheel this machine can run in a fresh virtualenv and records a script with `--out-dir`. The workflow runs both.
   - Record with the CodeTracer release this recorder ships with: `just check-released-codetracer <linux cp312 wheel> <codetracer-version>` follows the Python guide on a fresh Ubuntu 24.04 and needs a recording. Set `CODETRACER_RELEASE` in the workflow's `released-codetracer` job to that release; the job runs the same check, and publishing waits for it. A `--help` smoke does not show that `ct record` can start the recorder: 0.3.0 passed it and could not record with CodeTracer 26.10.1.
4. **Prepare the release tag**
   - Commit changes following Conventional Commits (`feat:`/`fix:` etc.).
   - Run `git tag -a recorder-vX.Y.Z -m "codetracer-python-recorder vX.Y.Z"` and push with `git push origin recorder-vX.Y.Z`.
   - If a dry run is required, trigger `workflow_dispatch` on the release workflow with the desired tag before creating it.
5. **Trigger CI publishing**
   - Monitor the `recorder-release` workflow.
   - Verify that TestPyPI publishing succeeds and smoke tests pass on all platforms.
6. **Promote to PyPI**
   - Approve the protected “Promote to PyPI” environment to publish the previously built artefacts.
   - Confirm the workflow completes without errors.
7. **Post-release tasks**
   - Validate installation directly from PyPI on Linux, macOS, and Windows for Python 3.12 and 3.13 (`pip install codetracer-python-recorder && python -m codetracer_python_recorder --help`).
   - Publish or update release notes on GitHub (linking to `CHANGELOG.md`) and notify stakeholders.
   - Create follow-up issues for any tasks deferred from the release.

Refer to the Python Packaging User Guide packaging flow (<https://packaging.python.org/en/latest/flow/>)
and the maturin distribution guide (<https://www.maturin.rs/distribution.html>) for further detail on
packaging expectations.
