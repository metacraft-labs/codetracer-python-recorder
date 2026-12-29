# codetracer-python-recorder — Change Log

All notable changes to `codetracer-python-recorder` will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.4.0] - unreleased

The release date is set when the `recorder-v0.4.0` tag is made.

This release follows the CLI convention CodeTracer's `ct record` uses for every recorder, and writes the CTFS container version 5. It is released together with the CodeTracer release that starts the recorder with `--out-dir` and reads that container, and it works with no earlier CodeTracer: 25.11 starts the recorder with `--trace-dir --format json` and reads a JSON trace, and 26.10 reads containers up to version 4. Keep 0.3.0 for those releases (`pip install "codetracer_python_recorder<0.4"`).

### Breaking

- The package is licensed under the Apache License 2.0, like the rest of the repository since June 2026. Releases up to and including 0.3.0 remain under the MIT licence.
- `--trace-dir` is now `--out-dir` (short form `-o`). When it is not given, the recorder writes to `$CODETRACER_PYTHON_RECORDER_OUT_DIR`, and then to `./trace-out`.
- The recorder writes one CTFS container (`<program>.ct`) and no JSON trace. `--format` and `CODETRACER_FORMAT` are removed; convert a recording with `ct print` to read it as JSON or text.
- `trace_metadata.json` and the other JSON sidecars are no longer written; the metadata is inside the container.
- Recorder options end at the script path. Whatever follows it reaches the script unchanged, including `-o`, `--version`, `--help` and `--log-level`; before, the recorder took these for itself. Recorder options belong before the script.
- No source archive (sdist) is published: it cannot build on its own. Wheels cover the platforms 0.3.0 had: Linux x86_64 and aarch64 (manylinux2014), macOS arm64 and x86_64, and Windows x86_64, each for CPython 3.12 and 3.13. On any other platform, `pip install` reports that no distribution matches.

### Added

- `--version` / `-V`.
- `CODETRACER_PYTHON_RECORDER_DISABLED=1` runs the program without recording it.
- `--pytest ARGS...` and `--unittest ARGS...` record a test run; everything after the flag goes to the test framework. A built-in filter leaves out the framework's own code; `--no-framework-filters` turns it off.
- WSGI and ASGI middleware (`codetracer_python_recorder.middleware`) record each HTTP request as a span in the recording.
- Correlation markers: `mark_correlation_send` / `mark_correlation_recv` let a program declare where a value leaves it or arrives, so CodeTracer can follow the value from one recording into another.
- Assignment events are reconstructed from line events, so the recording shows which variable a line assigned.
- Minified sources are formatted with `black` when they are recorded, and the formatted view is stored in the recording. `--no-autoformat` or `CT_AUTOFORMAT=0` turns this off. `black` is now a runtime dependency.
- The trace filter chain is recorded in the container's metadata.

### Changed

- The recorder registers with `sys.monitoring` on `DEBUGGER_ID` (0) instead of the hard-coded optimizer id 5. `CODETRACER_MONITORING_TOOL_ID`, `--monitoring-tool-id`, and `configure_policy(monitoring_tool_id=...)` pin an id in the documented range 0 through 5. When the preferred id is not pinned and is already in use, the recorder takes the next free id among 3 and 4. A pinned id that is taken, or a search with no free id left, fails with an error naming the tool that holds each conflicting id. The id is released when the session stops. `CODETRACER_MONITORING_TOOL_ID=auto` or `configure_policy(monitoring_tool_id="auto")` clears a pin.
- The trace writer is the shared CTFS writer used by every CodeTracer recorder.
- PyO3 is 0.29.3, rustls 0.23.46, serde_with 3.21.0, zstd 0.13.4, serde_json 1.0.157 and url 2.5.9.
- For an argument of the wrong type, the `TypeError` names the argument in a note and no longer in its message.

### Fixed

- A multi-threaded program could hang while it was recorded, when a value's `__str__` released the GIL inside a monitoring callback.
- A script that ends with an uncaught exception now records an `Error` event and its traceback, and the recording carries copies of the recorded sources.
- `sys.exit()` and `sys.exit(None)` count as status 0, and `sys.exit("message")` prints the message to stderr and counts as status 1, as in `python script.py`. As before, the recorder returns the script's status only with `--propagate-script-exit`.
- Output written to stderr is recorded as stderr, and captured output is attributed to the nearest frame that has a source file.
- With `--io-capture=proxies+fd`, output written straight to file descriptors 1 and 2 is no longer lost when recording stops.
- Module names: a file is never named after its package; a module whose name segment starts with a digit is named by its path; `sys.path` entries match only at a path separator, and entries that are not strings are skipped.
- A call's entry step is the function's definition line.
- The non-local monitoring callbacks (`RAISE`, `RERAISE`, `EXCEPTION_HANDLED`, `PY_UNWIND`, `PY_THROW`, `C_RETURN`, `C_RAISE`) can no longer return `sys.monitoring.DISABLE`, which CPython 3.12 and 3.13 reject with `ValueError`.
- A program that replaces itself with `os.exec*` (a launcher script) keeps its steps: the CLI closes the recording on CPython's `os.exec` audit event. The trace of such a program held no step. The same holds for a recording started by `CODETRACER_TRACE`. When an exec fails only in the kernel (no `#!` line, a missing interpreter, too long an argument list), the program goes on unrecorded and the recorder says so.

## [0.3.0] - 2025-10-28

### Added

- Balanced call-stack handling for generators, coroutines, and unwinding frames by subscribing to `PY_YIELD`, `PY_UNWIND`, `PY_RESUME`, and `PY_THROW`, mapping resume/throw events to `TraceWriter::register_call`, yield/unwind to `register_return`, and capturing `PY_THROW` arguments as `exception` using the existing value encoder. Added Python + Rust integration tests that drive `.send()`/`.throw()` on coroutines and generators to guarantee the trace stays balanced and that exception payloads are recorded.

### Changed

- Module-level call events now prefer the frame's `__name__`, fall back to filter hints, `sys.path`, and package markers, and no longer depend on the legacy resolver/cache. The globals-derived naming flag now defaults to enabled so direct scripts record `<__main__>` while package imports emit `<pkg.mod>`, with CLI and environment overrides available for the legacy resolver.
- The CLI now exits with `0` when recording succeeds regardless of the traced script’s status, records a warning when suppressing non-zero script exits, and exposes `--propagate-script-exit` / `CODETRACER_PROPAGATE_SCRIPT_EXIT` / `configure_policy(propagate_script_exit=True)` to restore passthrough semantics.

## [0.2.0] - 2025-10-17

### Added

- Added configurable trace filters backed by layered TOML files with glob/regex/literal selectors for packages, files, objects, and value domains, strict schema validation via `TraceFilterConfig::from_paths`, and explicit `allow`/`redact`/`drop` value policies summarised with SHA-256 digests.
- Added `TraceFilterEngine` and runtime wiring that cache scope resolutions, gate tracing, substitute `<redacted>` for filtered payloads, drop suppressed variables entirely, and emit per-kind redaction/drop counters alongside filter summaries in `trace_metadata.json`.
- Exposed configurable filters through the Python API, auto-start hook, CLI (`--trace-filter`), and `CODETRACER_TRACE_FILTER` environment variable while always prepending the built-in default filter that skips stdlib noise and redacts common secrets before layering project overrides.
- Added filter-focused documentation and benchmarking coverage, including onboarding and README guides plus Criterion + Python smoke benchmarks orchestrated by `just bench`.
- Introduced a line-aware IO capture pipeline that records stdout/stderr chunks with `{path_id, line, frame_id}` attribution via the shared `LineSnapshotStore` and multi-threaded `IoEventSink`.
- Added `LineAwareStdout`, `LineAwareStderr`, and `LineAwareStdin` proxies that forward to the original streams while batching writes on newline, explicit `flush()`, 5 ms idle gaps, and step boundaries.
- Added policy, CLI, and environment toggles for IO capture (`--io-capture`, `configure_policy(io_capture_line_proxies=..., io_capture_fd_fallback=...)`, `CODETRACER_CAPTURE_IO`) alongside the `ScopedMuteIoCapture` guard that suppresses recursive recorder logging.
- Added an optional FD mirror fallback that duplicates `stdout`/`stderr`, diffs native writes against the proxy ledger, emits `mirror`-flagged `IoChunk`s, and restores descriptors on teardown.
- Documented IO capture behaviour in the README with ADR 0008 context, manual smoke instructions, and troubleshooting steps for replaced `sys.stdout` / `sys.stderr`.
- Documented the error-handling policy in the README, including the `RecorderError` hierarchy, policy hooks, JSON error trailers, exit codes, and sample handlers for structured failures.
- Added an onboarding guide at `docs/onboarding/error-handling.md` with migration steps for downstream tools.
- Added contributor guidance for assertions: prefer `bug!` / `ensure_internal!` over `panic!` / `.unwrap()`, and pair `debug_assert!` with classified errors.

## [0.1.0] - 2025-10-13

### Added

- Initial public release of the Rust-backed recorder with PyO3 bindings.
- Python façade (`codetracer_python_recorder`) exposing `start`, `stop`, `trace`, and the CLI entry point (`python -m codetracer_python_recorder`).
- Support for generating `trace_metadata.json` and `trace_paths.json` artefacts compatible with the Codetracer db-backend importer.
- Cross-platform packaging targeting CPython 3.12 and 3.13 on Linux (manylinux2014 `x86_64`/`aarch64`), macOS universal2, and Windows `amd64`.

[Unreleased]: https://github.com/metacraft-labs/codetracer-python-recorder/compare/recorder-v0.4.0...HEAD
[0.4.0]: https://github.com/metacraft-labs/codetracer-python-recorder/compare/recorder-v0.3.0...recorder-v0.4.0
[0.3.0]: https://github.com/metacraft-labs/codetracer-python-recorder/compare/recorder-v0.2.0...recorder-v0.3.0
[0.2.0]: https://github.com/metacraft-labs/codetracer-python-recorder/compare/recorder-v0.1.0...recorder-v0.2.0
[0.1.0]: https://github.com/metacraft-labs/codetracer-python-recorder/releases/tag/recorder-v0.1.0
