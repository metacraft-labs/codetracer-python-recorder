mod agents

default:
    @just --list

alias t := test
alias fmt := format

# Development helpers for the monorepo

# Python version used for development.
#
# NOT stated here any more. `.python-version` is the single source, and uv
# reads it NATIVELY -- `uv sync` with no `-p` picks the interpreter that file
# names, and `uv python install` will fetch it if the host lacks it. So the way
# to make this recipe follow the pin is to stop passing `-p` at all, which is
# also the only way that works on the native Windows lane, where `just` cannot
# portably shell out to read a file.
#
# This variable used to say "3.13" while `just dev` in fact produced a 3.12
# `.venv` -- uv took the first interpreter on PATH satisfying `requires-python`,
# and which one that was depended on the ORDER of the flake devShell's package
# list. The declaration and the artefact disagreed, and the artefact won.

# Python versions used for multi-version testing/building with uv.
#
# This is the SUPPORT MATRIX -- a different claim from "the version we build
# against", which is `.python-version`. The declared version must be one of
# these; codetracer's scripts/test-python-version-alignment.sh checks that it
# is, and that both are admitted by `requires-python` in
# codetracer-python-recorder/pyproject.toml.
PY_VERSIONS := "3.12 3.13"
PY_SHORT_VERSIONS := "12 13"

# Print toolchain versions to verify the dev environment
env:
    uv --version
    python3 --version
    cargo --version
    rustc --version
    maturin --version

clean:
    rm -rf .venv **/__pycache__ **/*.pyc **/*.pyo **/.pytest_cache
    rm -rf codetracer-python-recorder/target codetracer-python-recorder/**/*.so

# Test that Nix packages build cleanly
nix-test:
    nix flake check
    nix build .#codetracer-pure-python-recorder --no-link
    nix build .#codetracer-python-recorder --no-link
    just test-nix-package

# Create a clean local virtualenv for Python tooling (without editable packages
# installed).
#
# This is `uv sync`, which reads `.python-version` -- the single source. To
# exercise another interpreter from PY_VERSIONS, set `UV_PYTHON` for the whole
# session (`UV_PYTHON=3.13 just venv dev test`); that is what the multi-version
# CI matrix does, and it is the ONLY thing that should ever override it.
#
# This recipe used to take the version as an argument and pass it as
# `uv sync -p`. That governed this one `uv sync` and nothing after it: every
# later recipe calls `uv run`, which re-resolves the interpreter from
# `.python-version` and recreates `.venv` when the two disagree. So
# `just venv 3.13 dev` built and tested on 3.12, and CI's "Python 3.13" lane
# never ran on 3.13. `UV_PYTHON` is read by every uv invocation, so it cannot
# be dropped half way. `check-python` below asserts the result.
venv:
    uv sync

# Fail unless the interpreter `uv run` resolves is Python VERSION (major.minor).
#
# Every CI job that names a Python version runs this before its first test
# step, so a lane cannot test on a different interpreter than its name says.
# It asks `uv run` itself rather than reading `.venv/pyvenv.cfg`: the
# environment the tests see is whatever `uv run` resolves at that moment, and
# that resolution is what used to go wrong (see `venv`).
# tests/test_ci_python_lanes.py checks that the workflows call it.
check-python version:
    uv run python scripts/check_python_version.py '{{ version }}'

# Build the module in dev mode
dev:
    uv run --directory codetracer-python-recorder maturin develop --uv --features integration-test

# Build the `ct-print` decoder the Python tests shell out to, at the fixed
# sibling path ../codetracer-trace-format-nim/ct-print where
# tests/python/support/ctfs.py and test_cli_integration.py look for it (unless
# CT_PRINT points elsewhere). `py-test` and `coverage-python` need it: their
# CTFS round-trip tests fail with "ct-print binary missing" without it. Every
# CI job that runs those recipes calls this one first, so the compile command
# lives here once rather than in each job. `repro build` / `repro test` do not
# use it: repro.nim constructs the same binary through the sibling's own
# `buildCtPrint` edge.
ct-print:
    cd "{{ justfile_directory() }}/../codetracer-trace-format-nim" && \
        nim c -d:release -p:src -o:ct-print src/codetracer_ct_print.nim

# Run unit tests of dev build (dev ensures integration-test feature is built)
test: dev cargo-test py-test verify-cli-convention

# Verify the CLI matches Recorder-CLI-Conventions.md (§4 CTFS-only, §5 env vars).
# Runs the shell guard at tests/verify-cli-convention-no-silent-skip.sh which
# inspects --help output, source-level env-var references, and the absence of
# any --format flag wiring.  Wired into both `just test` and `just lint` so the
# convention contract cannot regress silently.
verify-cli-convention:
    PYTHON_RECORDER_PYTHON="$(uv run --directory codetracer-python-recorder which python)" \
        bash codetracer-python-recorder/tests/verify-cli-convention-no-silent-skip.sh

# Run Rust unit tests without default features to link Python C library.
#
# `cargo test --doc` is separate because nextest does not execute doctests.
# The compile-fail doctest on `Tracer::on_raise` is the guarantee that a
# non-local monitoring callback cannot return `CallbackOutcome::DisableLocation`.
cargo-test:
    uv run cargo nextest run --manifest-path codetracer-python-recorder/Cargo.toml --workspace --no-default-features
    uv run cargo test --doc --manifest-path codetracer-python-recorder/Cargo.toml --workspace --no-default-features

bench:
    just venv
    ROOT="$(pwd)"; \
    PYTHON_BIN="$ROOT/.venv/bin/python"; \
    if [ ! -x "$PYTHON_BIN" ]; then \
        PYTHON_BIN="$ROOT/.venv/Scripts/python.exe"; \
    fi; \
    if [ ! -x "$PYTHON_BIN" ]; then \
        echo "Python interpreter not found. Run 'just venv' first."; \
        exit 1; \
    fi; \
    PERF_DIR="$ROOT/codetracer-python-recorder/target/perf"; \
    mkdir -p "$PERF_DIR"; \
    PYO3_PYTHON="$PYTHON_BIN" uv run cargo bench --manifest-path codetracer-python-recorder/Cargo.toml --no-default-features --bench trace_filter && \
    CODETRACER_TRACE_FILTER_PERF=1 \
    CODETRACER_TRACE_FILTER_PERF_OUTPUT="$PERF_DIR/trace_filter_py.json" \
    uv run --group dev --group test pytest codetracer-python-recorder/tests/python/perf/test_trace_filter_perf.py -q

py-test:
    uv run --group dev --group test --group web pytest codetracer-python-recorder/tests/python codetracer-pure-python-recorder tests/test_ci_sibling_provisioning.py tests/test_ci_python_lanes.py tests/test_release_workflow.py

lint: lint-rust lint-errors verify-cli-convention verify-ci-siblings lint-python-indentation lint-rust-format

# Every CI job takes the trace-format siblings at the revision repro.lock pins,
# through setup-dev-env / clone-siblings and nothing else. Also part of
# `just test` through `py-test`.
verify-ci-siblings:
    uv run --group dev pytest tests/test_ci_sibling_provisioning.py

lint-rust-format:
    uv run cargo fmt --manifest-path codetracer-python-recorder/Cargo.toml --all -- --check

lint-rust:
    uv run cargo clippy --manifest-path codetracer-python-recorder/Cargo.toml --workspace --no-default-features -- -D clippy::panic

lint-python-indentation:
    uv run python3 tools/check_python_indentation.py

lint-errors:
    uv run python3 codetracer-python-recorder/scripts/lint_no_unwraps.py

# Run tests only on the pure recorder
test-pure:
    uv run --group dev --group test pytest codetracer-pure-python-recorder

# Inspect ad-hoc error handling patterns across the Rust/Python recorder
errors-audit:
    @echo "== PyRuntimeError construction =="
    @rg --color=never --no-heading -n "PyRuntimeError::new_err" codetracer-python-recorder/src codetracer-python-recorder/tests codetracer-python-recorder/codetracer_python_recorder || true
    @echo
    @echo "== unwrap()/expect()/panic! usage =="
    @rg --color=never --no-heading -n "\\.unwrap\\(" codetracer-python-recorder/src || true
    @rg --color=never --no-heading -n "\\.expect\\(" codetracer-python-recorder/src || true
    @rg --color=never --no-heading -n "panic!" codetracer-python-recorder/src || true
    @echo
    @echo "== Python-side bare RuntimeError/ValueError =="
    @rg --color=never --no-heading -n "raise RuntimeError" codetracer-python-recorder/codetracer_python_recorder || true
    @rg --color=never --no-heading -n "raise ValueError" codetracer-python-recorder/codetracer_python_recorder || true

# Generate combined coverage artefacts for both crates
coverage:
    just coverage-rust
    just coverage-python

coverage-rust:
    mkdir -p codetracer-python-recorder/target/coverage/rust
    LLVM_COV="$(command -v llvm-cov)" LLVM_PROFDATA="$(command -v llvm-profdata)" \
        uv run cargo llvm-cov nextest --manifest-path codetracer-python-recorder/Cargo.toml --no-default-features --lcov --output-path codetracer-python-recorder/target/coverage/rust/lcov.info
    LLVM_COV="$(command -v llvm-cov)" LLVM_PROFDATA="$(command -v llvm-profdata)" \
        uv run cargo llvm-cov report --summary-only --json --manifest-path codetracer-python-recorder/Cargo.toml --output-path codetracer-python-recorder/target/coverage/rust/summary.json
    python3 codetracer-python-recorder/scripts/render_rust_coverage_summary.py \
        codetracer-python-recorder/target/coverage/rust/summary.json --root "$(pwd)"

coverage-python:
    mkdir -p codetracer-python-recorder/target/coverage/python
    uv run --group dev --group test --group web pytest --cov=codetracer_python_recorder --cov-report=term --cov-report=xml:codetracer-python-recorder/target/coverage/python/coverage.xml --cov-report=json:codetracer-python-recorder/target/coverage/python/coverage.json codetracer-python-recorder/tests/python

# Build the module in release mode
build:
    just venv
    uv run --directory codetracer-python-recorder maturin build --release

# Build wheels for all target Python versions with maturin
build-all:
    just venv
    uv run --directory codetracer-python-recorder maturin build --release --interpreter {{PY_VERSIONS}}

# Smoke the built Rust wheels across versions using uv
test-all:
    for v in {{PY_SHORT_VERSIONS}}; do \
        file=(codetracer-python-recorder/target/wheels/codetracer_python_recorder-*-cp3$v-cp3$v-*.whl); \
        file="${file[0]}"; \
        uv run -p "python3.$v" --with "${file}" --with pytest -- pytest -q; \
    done

# Install a freshly built artifact and run a CLI smoke test
smoke-wheel artifact="wheel" interpreter=".venv/bin/python":
    just build
    VENV_DIR="$(mktemp -d)"; \
    trap 'rm -rf "$VENV_DIR"' EXIT; \
    "{{interpreter}}" -m venv "$VENV_DIR"; \
    VENV_PY="$VENV_DIR/bin/python"; \
    if [ ! -x "$VENV_PY" ]; then \
        VENV_PY="$VENV_DIR/Scripts/python.exe"; \
    fi; \
    "$VENV_PY" -m pip install --upgrade pip; \
    FILE="$("$VENV_PY" scripts/select_recorder_artifact.py --wheel-dir codetracer-python-recorder/target/wheels --mode "{{artifact}}")"; \
    "$VENV_PY" -m pip install "$FILE"; \
    "$VENV_PY" -m codetracer_python_recorder --help >/dev/null

# Record with a RELEASED CodeTracer (its tag, e.g. 26.10.1) on a fresh Ubuntu
# 24.04 container, as the Python guide says, using a built wheel (or a requirement such as
# codetracer_python_recorder==0.4.0). The release workflow runs the same check
# (job released-codetracer). Needs docker or podman.
check-released-codetracer wheel codetracer:
    #!/usr/bin/env bash
    set -euo pipefail
    # docker first: the CI job uses it. Rootless podman can hang in dpkg while
    # it unpacks a package that replaces files of the image.
    engine=$(command -v docker || command -v podman)
    target='{{wheel}}'; mounts=()
    if [[ "$target" == *.whl ]]; then
        mounts=(-v "$(realpath "$target"):/wheels/$(basename "$target"):ro")
        target="/wheels/$(basename "$target")"
    fi
    "$engine" run --rm --pull=always -v "$PWD/scripts/check-released-codetracer.sh:/check.sh:ro" \
        "${mounts[@]}" docker.io/library/ubuntu@sha256:541f4bc68ba6724c7bbf055e3f8e9fd1be134f690a5521a22e7904249ed82f09 sh /check.sh "$target" '{{codetracer}}'

# Format Rust code
format-rust:
    cargo fmt --manifest-path codetracer-python-recorder/Cargo.toml --all

# Format Python code
format-python:
    uv run ruff format codetracer-python-recorder codetracer-pure-python-recorder

# Format Nix files
format-nix:
    if command -v nixfmt >/dev/null; then find . -name '*.nix' -print0 | xargs -0 nixfmt; fi

# Format all code
format:
    just format-rust
    just format-python
    just format-nix

# Bump version across all pyproject.toml files (usage: just bump-version patch)
bump-version component:
    python3 scripts/bump_version.py {{component}} --all

# --- M13: Packaging UX Standardization ---
# Implements Repo-Requirements.md §2.5 packaging UX for the Python
# language-ecosystem recorder. The Python recorder publishes a single
# channel (pypi); the shortcuts are kept for symmetry with the spec.

# Build a release artifact for the given channel.
# Supported channels: pypi
build-package channel:
    #!/usr/bin/env bash
    set -euo pipefail
    case "{{channel}}" in
        pypi)
            just build
            ;;
        *)
            echo "::error::unknown channel '{{channel}}'. Python recorder only supports 'pypi'." >&2
            exit 1
            ;;
    esac

# Verify the artifact produced by `build-package <channel>`.
verify-package channel:
    #!/usr/bin/env python3
    import os, shutil, subprocess, sys, zipfile
    from pathlib import Path
    ch = "{{channel}}"
    strict = os.environ.get("CT_VERIFY_STRICT") == "1"
    if ch != "pypi":
        print(f"::error::unknown channel {ch!r}; Python recorder only supports 'pypi'")
        sys.exit(1)
    wheel_dir = Path("codetracer-python-recorder/target/wheels")
    wheels = list(wheel_dir.glob("*.whl")) if wheel_dir.exists() else []
    if not wheels:
        print(f"[verify] no wheels in {wheel_dir} — run `just build-package pypi` first")
        sys.exit(0 if not strict else 1)
    if shutil.which("twine"):
        subprocess.run(["twine", "check", *map(str, wheels)], check=True)
    else:
        if strict:
            print("::error::twine required in strict mode"); sys.exit(1)
        print("[verify] SKIP: twine not on PATH")
    for w in wheels:
        with zipfile.ZipFile(w) as zf:
            names = zf.namelist()
        if not any("codetracer_python_recorder" in n for n in names):
            print(f"::error::wheel {w.name} missing codetracer_python_recorder package")
            sys.exit(1)
        print(f"[verify] wheel {w.name} OK")

# Per-channel shortcuts (only pypi for Python).
build-wheel:
    just build-package pypi

verify-wheel:
    just verify-package pypi

# RS-M5 — record the Flask demo app under the recorder and open the recorded
# session in the CodeTracer GUI with its Request Panel populated.
#
# This is the Python row of the `just demo-request-panel <lang>` convention
# established by codetracer's RS-M4 recipe.  The container-production half lives
# here (only this repo can record Python); the GUI half is codetracer's, so
# `direnv exec ../codetracer just demo-request-panel python` calls back into this
# recipe with `CODETRACER_DEMO_DIR` set and then opens the result.
#
# What is real: a real Flask app served over real HTTP by a real recorded
# process, and real `web-request` span records in the container's `spans.dat`
# (meta.dat bit 13 set by the writer because spans were registered).  Nothing is
# synthesised — that was RS-M4's demo, which this replaces for Python.
#
# FRAMEWORK selects the demo app: flask (default), django or fastapi.
demo-request-panel-python FRAMEWORK="flask":
    #!/usr/bin/env bash
    set -euo pipefail
    demo_dir="${CODETRACER_DEMO_DIR:-${XDG_DATA_HOME:-$HOME/.local/share}/codetracer/demos/request-panel-python}"
    echo "=== RS-M5 Request Panel demo — python/{{FRAMEWORK}} ==="
    rm -rf "$demo_dir"
    mkdir -p "$demo_dir"
    # `--group web` supplies Flask / Django / FastAPI; the recorder itself comes
    # from the `test` group, so the demo always runs against the built extension.
    uv run --group dev --group test --group web python \
        test-programs/web/session_driver.py \
        --framework {{FRAMEWORK}} --trace-dir "$demo_dir" --print-spans
    echo "[demo] recorded session in $demo_dir"
    if [ -n "${CODETRACER_DEMO_RECORD_ONLY:-}" ]; then
      # Invoked as the container-production half of codetracer's
      # `just demo-request-panel python`, which opens the GUI itself.
      exit 0
    fi
    if command -v ct >/dev/null 2>&1; then
      echo "[demo] launching the GUI; the REQUESTS panel docks itself once the"
      echo "[demo] first delta arrives (bottom edge strip if you close it)."
      exec ct replay -t "$demo_dir"
    fi
    echo "[demo] no 'ct' on PATH — open it by hand with:"
    echo "         ct replay -t $demo_dir"
    echo "[demo] (or run this through codetracer's recipe, which supplies ct:"
    echo "         direnv exec ../codetracer just demo-request-panel python)"

# RS-M5 — regenerate the committed Python request-panel fixture consumed by
# codetracer's `vm_python_request_panel_rows` ViewModel test.
#
# OUT is a directory in the codetracer checkout; the recorded trace folder (the
# `.ct` container plus the recorded app source) is written there.  Run this
# whenever the demo app or the span metadata changes, then commit the result in
# codetracer — the fixture is checked in so the ViewModel test needs no Python
# toolchain.
record-request-panel-fixture OUT FRAMEWORK="flask":
    #!/usr/bin/env bash
    set -euo pipefail
    rm -rf "{{OUT}}"
    mkdir -p "{{OUT}}"
    uv run --group dev --group test --group web python \
        test-programs/web/session_driver.py \
        --framework {{FRAMEWORK}} --trace-dir "{{OUT}}" --print-spans
    echo "[fixture] wrote {{OUT}}"

# Entering the dev shell from another git repository must write nothing there.
# Runs `nix develop`, so it is not part of the in-shell test recipes.
test-dev-shell:
    bash tests/test_dev_shell_writes_nothing_elsewhere.sh

# The flake's recorder package builds without sibling checkouts, and the
# store-built package records a program. Runs `nix build`, so like test-dev-shell
# it is not part of the in-shell test recipes.
test-nix-package:
    bash tests/test_nix_package_builds.sh

# Run every hook in .pre-commit-config.yaml over the whole tree.
check-hooks:
    PREK_NO_FAST_PATH=1 prek run --all-files
