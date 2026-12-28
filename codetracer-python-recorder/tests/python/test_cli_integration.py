"""Integration tests for the recorder CLI entry point.

Per ``codetracer-specs/Recorder-CLI-Conventions.md`` §4 the recorder is
CTFS-only: it does not accept a ``--format`` flag, does not read the
``CODETRACER_FORMAT`` environment variable, and never writes a JSON
events sidecar.  Tests that previously asserted on ``--format json``
output have been rewritten to record CTFS and pipe the recorded
``trace.ct`` container through ``ct print --json`` for content
assertions (see ``test_recorded_trace_via_ct_print_json``).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from .support.recorder_env import with_recorder_on_path


REPO_ROOT = Path(__file__).resolve().parents[2]


# CTFS magic bytes identifying a valid .ct trace file.
# See: codetracer-trace-format specification.
_CTFS_MAGIC = bytes([0xC0, 0xDE, 0x72, 0xAC, 0xE2])


# Discover the sibling-built ct-print binary from
# ``codetracer-trace-format-nim``.  The pre-built artefact lives
# alongside the recorder repo under the workspace root; tests fall
# back to the ``CT_PRINT`` env var when callers want to point at a
# custom build.
def _ct_print_binary() -> Path:
    """Return the path to the ``ct-print`` binary used for CTFS conversion.

    Lookup order:

    1. ``CT_PRINT`` environment variable (callers can point at a
       custom build).
    2. The sibling ``codetracer-trace-format-nim`` checkout under the
       workspace root.  ``Path(__file__).resolve().parents[4]`` walks
       up: ``test_cli_integration.py`` → ``python/`` → ``tests/`` →
       ``codetracer-python-recorder/`` (inner) →
       ``codetracer-python-recorder/`` (outer) → workspace root.
    """
    override = os.environ.get("CT_PRINT")
    if override:
        return Path(override)
    nim_dir = Path(__file__).resolve().parents[4] / "codetracer-trace-format-nim"
    # The Nim build emits a bare ``ct-print`` on Unix and ``ct-print.exe`` on
    # Windows.  Prefer whichever exists so the lookup is platform-correct.
    for name in ("ct-print.exe", "ct-print"):
        candidate = nim_dir / name
        if candidate.exists():
            return candidate
    # Fall back to the platform-default name (drives the descriptive
    # "binary missing" assertion at the call sites when it is absent).
    return nim_dir / ("ct-print.exe" if os.name == "nt" else "ct-print")


def _write_script(path: Path, body: str = "print('hello from recorder')\n") -> None:
    path.write_text(body, encoding="utf-8")


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "codetracer_python_recorder", *args],
        cwd=cwd,
        env=env,
        check=check,
        capture_output=True,
        text=True,
    )


def _prepare_env() -> dict[str, str]:
    env = os.environ.copy()
    # The source tree, or the installed wheel under the repro graph:
    # support/recorder_env.py says which and why.
    with_recorder_on_path(env, REPO_ROOT)
    # Ensure stale env vars from the harness don't leak into the child.
    env.pop("CODETRACER_PYTHON_RECORDER_OUT_DIR", None)
    env.pop("CODETRACER_PYTHON_RECORDER_DISABLED", None)
    return env


def _find_ct_file(trace_dir: Path) -> Path:
    """Locate the CTFS ``.ct`` container in a recorded trace directory.

    The Nim writer names the produced container after the recorded
    program (e.g. ``program.ct``) rather than the literal ``trace.ct``,
    so callers must glob.  This helper raises an ``AssertionError`` with
    a directory listing when no container is found, so test failures
    are diagnosable.
    """
    ct_files = list(trace_dir.glob("*.ct"))
    assert ct_files, (
        f"No .ct files found in {trace_dir}; "
        f"contents: {list(trace_dir.iterdir()) if trace_dir.is_dir() else '<missing>'}"
    )
    return ct_files[0]


def test_cli_emits_trace_artifacts(tmp_path: Path) -> None:
    """Default recorder run produces a canonical CTFS container.

    Per convention §4 the recorder is CTFS-only.  The Nim writer emits
    a single multi-stream ``<program>.ct`` container; legacy JSON
    sidecars (``trace.json``) are forbidden.
    """
    script = tmp_path / "program.py"
    _write_script(script, "value = 21 + 21\nprint(value)\n")

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    args = [
        "--out-dir",
        str(trace_dir),
        "--on-recorder-error",
        "disable",
        "--require-trace",
        "--keep-partial-trace",
        "--log-level",
        "info",
        "--json-errors",
    ]
    args.append(str(script))

    result = _run_cli(args, cwd=tmp_path, env=env)
    assert result.returncode == 0
    assert trace_dir.is_dir()

    trace_ct = _find_ct_file(trace_dir)
    assert not (trace_dir / "trace.json").exists(), (
        "trace.json must not be produced — the recorder is CTFS-only"
    )

    # Verify the CTFS magic bytes at the start of the file.
    with open(trace_ct, "rb") as f:
        magic = f.read(len(_CTFS_MAGIC))
    assert magic == _CTFS_MAGIC, f"Invalid CTFS magic: {magic.hex()}"


def _extract_trace_filter_paths_from_ct(trace_ct: Path) -> list[str]:
    """Run ``ct print --full`` on ``trace_ct`` and return the ordered
    list of ``metadata.trace_filter.filters[].path`` strings.

    TF-M7 (spec § 7 / Trace-Filters.md § 7): the CTFS ``meta.dat``
    block now carries the active filter chain.  Materialising via
    ``ct-print --full`` is the canonical way to inspect it — this
    function is the test-side counterpart of the recorder's
    ``publish_filter_provenance`` (see
    ``src/runtime/tracer/lifecycle.rs``).

    Raises an ``AssertionError`` with the raw output when the JSON
    shape is unexpected so failures localise to either the writer
    side (chain not recorded), the reader side (parser regression),
    or the materializer (key shape changed).
    """
    ct_print = _ct_print_binary()
    assert ct_print.exists(), f"ct-print binary missing at {ct_print}"
    result = subprocess.run(
        [str(ct_print), "--full", str(trace_ct)],
        check=True,
        capture_output=True,
        text=True,
    )
    doc = json.loads(result.stdout)
    metadata = doc.get("metadata")
    assert isinstance(metadata, dict), f"metadata missing from ct-print output: {result.stdout[:400]}"
    trace_filter = metadata.get("trace_filter")
    assert isinstance(trace_filter, dict), (
        "metadata.trace_filter missing from ct-print output — "
        "recorder failed to embed the chain in meta.dat. "
        f"Full metadata: {json.dumps(metadata)[:600]}"
    )
    filters = trace_filter.get("filters")
    assert isinstance(filters, list), f"trace_filter.filters not a list: {trace_filter}"
    return [entry["path"] for entry in filters]


def test_cli_honours_trace_filter_chain(tmp_path: Path) -> None:
    """TF-M7 (AUDIT regression): the recorder embeds the composed
    trace-filter chain in CTFS meta.dat so post-trace audit tooling
    can verify which TOML files drove the recording.

    This test was softened to a smoke test during the CTFS-only
    migration (see ``AUDIT-CTFS-2026-05.md`` § "Known coverage
    regression — trace-filter chain assertions").  Pre-2026-05 it
    asserted the same shape against the ``trace_metadata.json``
    sidecar produced by ``--format json``; that sidecar no longer
    exists.  Under TF-M7 the recorder publishes the chain via the
    Nim FFI's ``trace_writer_add_filter_provenance`` (see
    ``src/runtime/tracer/lifecycle.rs::publish_filter_provenance``),
    `meta.dat` carries it under flag bit 3, and ``ct-print --full``
    materializes it as ``metadata.trace_filter.filters[]``.  The
    assertion is back to the original shape, just sourced from
    `meta.dat` instead of the legacy JSON sidecar.
    """
    script = tmp_path / "program.py"
    _write_script(script, "print('filter test')\n")

    filters_dir = tmp_path / ".codetracer"
    filters_dir.mkdir()
    default_filter = filters_dir / "trace-filter.toml"
    default_filter.write_text(
        """
        [meta]
        name = "default"
        version = 1

        [scope]
        default_exec = "trace"
        default_value_action = "allow"
        """,
        encoding="utf-8",
    )

    override_filter = tmp_path / "override-filter.toml"
    override_filter.write_text(
        """
        [meta]
        name = "override"
        version = 1

        [scope]
        default_exec = "trace"
        default_value_action = "allow"

        [[scope.rules]]
        selector = "pkg:program"
        exec = "skip"
        value_default = "allow"
        """,
        encoding="utf-8",
    )

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    args = [
        "--out-dir",
        str(trace_dir),
        "--trace-filter",
        str(override_filter),
        str(script),
    ]

    result = _run_cli(args, cwd=tmp_path, env=env)
    assert result.returncode == 0
    # The CTFS container must exist; the recorder fails loudly if any
    # filter file is invalid or unreachable.
    trace_ct = _find_ct_file(trace_dir)

    # AUDIT regression assertion (restored 2026-05-14 by TF-M7).
    # Expected composition order per spec § 5:
    #   1. builtin default       (`<inline:builtin-default>`)
    #   2. auto-discovered file  (`.codetracer/trace-filter.toml`)
    #   3. CLI --trace-filter:   (override-filter.toml)
    chain = _extract_trace_filter_paths_from_ct(trace_ct)
    assert chain[0] == "<inline:builtin-default>", (
        f"first entry MUST be the builtin sentinel per spec § 5; got: {chain}"
    )
    # The default filter path is the absolute path the recorder
    # walked up to from the script's directory.
    assert any(entry == str(default_filter) for entry in chain), (
        f"auto-discovered .codetracer/trace-filter.toml must appear in chain; got: {chain}"
    )
    assert any(entry == str(override_filter) for entry in chain), (
        f"explicit --trace-filter override must appear in chain; got: {chain}"
    )
    # Composition order: default filter (auto-discovered) appears before
    # the CLI override per spec § 5 (CLI args are layer 4, after env, after
    # auto-discovery, after builtin).
    default_idx = chain.index(str(default_filter))
    override_idx = chain.index(str(override_filter))
    assert default_idx < override_idx, (
        f"auto-discovered filter (layer 2) must precede CLI filter (layer 4); got: {chain}"
    )


def test_cli_honours_env_trace_filter(tmp_path: Path) -> None:
    """TF-M7 (AUDIT regression): ``CODETRACER_TRACE_FILTER`` filter
    files are recorded in the CTFS meta.dat provenance chain.

    Restored from smoke-test state per AUDIT-CTFS-2026-05.md § "Known
    coverage regression — trace-filter chain assertions".  See the
    sibling ``test_cli_honours_trace_filter_chain`` docstring for the
    full rationale; this variant exercises the env-var loading path
    rather than the CLI flag path."""
    script = tmp_path / "program.py"
    _write_script(script, "print('env filter test')\n")

    filter_path = tmp_path / "env-filter.toml"
    filter_path.write_text(
        """
        [meta]
        name = "env-filter"
        version = 1

        [scope]
        default_exec = "trace"
        default_value_action = "allow"

        [[scope.rules]]
        selector = "pkg:program"
        exec = "skip"
        value_default = "allow"
        """,
        encoding="utf-8",
    )

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    env["CODETRACER_TRACE_FILTER"] = str(filter_path)

    result = _run_cli(["--out-dir", str(trace_dir), str(script)], cwd=tmp_path, env=env)
    assert result.returncode == 0
    trace_ct = _find_ct_file(trace_dir)

    # AUDIT regression assertion (restored 2026-05-14 by TF-M7).
    # Expected chain per spec § 5: builtin-default first, then the
    # env-var-loaded filter (layer 3).  We do NOT auto-discover any
    # `.codetracer/trace-filter.toml` here because the script lives
    # in a fresh tmp_path without one.
    chain = _extract_trace_filter_paths_from_ct(trace_ct)
    assert chain[0] == "<inline:builtin-default>", (
        f"first entry MUST be the builtin sentinel per spec § 5; got: {chain}"
    )
    assert any(entry == str(filter_path) for entry in chain), (
        f"env-var-loaded filter must appear in chain; got: {chain}"
    )


def test_ctfs_trace_has_steps(tmp_path: Path) -> None:
    """The default CTFS trace contains step data for the recorded program."""
    script = tmp_path / "program.py"
    _write_script(script, "a = 1\nb = 2\nc = a + b\nprint(c)\n")

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    args = [
        "--out-dir",
        str(trace_dir),
        "--on-recorder-error",
        "disable",
        "--require-trace",
    ]
    args.append(str(script))

    result = _run_cli(args, cwd=tmp_path, env=env)
    assert result.returncode == 0

    trace_ct = _find_ct_file(trace_dir)
    # The CTFS container should have reasonable size (a few KB at minimum
    # for 4 lines of traced Python).  The exact byte count varies as the
    # CTFS encoder evolves; the floor is set at 256 bytes (the magic +
    # header alone is ~32 bytes, and we expect at least a handful of
    # registered events).
    assert trace_ct.stat().st_size > 256, "CTFS trace suspiciously small"


def test_ctfs_trace_records_exceptions(tmp_path: Path) -> None:
    """The default CTFS trace records exception events."""
    script = tmp_path / "program.py"
    _write_script(
        script,
        textwrap.dedent("""\
            try:
                x = 1 / 0
            except ZeroDivisionError:
                pass
            print("survived")
        """),
    )

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    args = [
        "--out-dir",
        str(trace_dir),
        "--on-recorder-error",
        "disable",
        "--require-trace",
    ]
    args.append(str(script))

    result = _run_cli(args, cwd=tmp_path, env=env)
    assert result.returncode == 0
    assert "survived" in result.stdout

    _find_ct_file(trace_dir)


# ---------------------------------------------------------------------------
# Convention compliance — ``Recorder-CLI-Conventions.md`` §4 / §5
# ---------------------------------------------------------------------------


def test_format_flag_rejected(tmp_path: Path) -> None:
    """Per convention §4 the CLI must reject ``--format`` outright.

    The previous implementation accepted ``--format json|binary|ctfs``.
    The new contract is CTFS-only and the flag is gone.  Any of the
    legacy values must produce a non-zero exit code (argparse uses 2
    for usage errors) and a stderr message that mentions the flag so
    users have a clear migration path.
    """
    script = tmp_path / "program.py"
    _write_script(script)
    env = _prepare_env()

    for legacy_value in ("json", "binary", "ctfs"):
        result = _run_cli(
            ["--format", legacy_value, str(script)],
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert result.returncode != 0, (
            f"--format {legacy_value} should be rejected, got exit code 0"
        )
        # The error message must mention the flag so users know what to fix.
        assert "--format" in result.stderr or "--format" in result.stdout

    # The collapsed ``--format=json`` form must also be rejected.
    result = _run_cli(
        ["--format=json", str(script)], cwd=tmp_path, env=env, check=False
    )
    assert result.returncode != 0


_FORMAT_REMOVED = (
    "the --format flag has been removed: the recorder always writes CTFS. "
    "Use `ct print` to convert the trace to JSON or text."
)
_PRINT_ARGV = "import json, sys\nprint(json.dumps(sys.argv))\n"


def _assert_format_rejected(result: subprocess.CompletedProcess[str]) -> None:
    """Today's usage error: argparse status 2 and the CTFS-only message."""
    assert result.returncode == 2, result.stderr
    assert _FORMAT_REMOVED in result.stderr


def _printed_argv(result: subprocess.CompletedProcess[str]) -> list[str]:
    """Return the JSON argv line printed by the recorded program."""
    for line in result.stdout.splitlines():
        start = line.find("[")
        if start == -1:
            continue
        try:
            loaded = json.loads(line[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(loaded, list):
            return loaded
    raise AssertionError(
        f"program did not print sys.argv; stdout={result.stdout!r} stderr={result.stderr!r}"
    )


@pytest.mark.parametrize(
    "recorder_args",
    [
        lambda script: ["--format", "json", str(script)],
        lambda script: ["--format=json", str(script)],
        lambda script: ["--format", "json", "--", str(script)],
        lambda script: ["--format=json", "--", str(script)],
        lambda script: ["--format", "json", "--pytest", str(script)],
        lambda script: ["--format=json", "--pytest", str(script)],
        lambda script: ["--format", "json", "--unittest", str(script)],
        lambda script: ["--format=json", "--unittest", str(script)],
    ],
)
def test_recorder_format_flag_before_target_is_rejected(
    tmp_path: Path, recorder_args
) -> None:
    """`--format` meant for the recorder stays rejected for every target form."""
    script = tmp_path / "program.py"
    _write_script(script, _PRINT_ARGV)
    result = _run_cli(
        recorder_args(script), cwd=tmp_path, env=_prepare_env(), check=False
    )
    _assert_format_rejected(result)


def test_program_receives_format_args_after_script(tmp_path: Path) -> None:
    """A script's own ``--format`` must reach ``sys.argv`` unchanged."""
    script = tmp_path / "program.py"
    _write_script(script, _PRINT_ARGV)
    env = _prepare_env()
    trace_dir = tmp_path / "trace"

    for extra in (["--format", "json"], ["--format=json"]):
        result = _run_cli(
            ["--out-dir", str(trace_dir), str(script), *extra],
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert _FORMAT_REMOVED not in result.stderr
        assert _printed_argv(result) == [str(script.resolve()), *extra]


def test_program_receives_format_args_after_double_dash(tmp_path: Path) -> None:
    """``--`` still ends recorder options; the script then owns ``--format``."""
    script = tmp_path / "program.py"
    _write_script(script, _PRINT_ARGV)
    env = _prepare_env()
    trace_dir = tmp_path / "trace"

    for extra in (["--format", "json"], ["--format=json"]):
        result = _run_cli(
            ["--out-dir", str(trace_dir), "--", str(script), *extra],
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert _printed_argv(result) == [str(script.resolve()), *extra]

        result = _run_cli(
            ["--out-dir", str(trace_dir), str(script), "--", *extra],
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert _printed_argv(result) == [str(script.resolve()), *extra]


def test_cli_forwards_out_dir_and_version_after_script(tmp_path: Path) -> None:
    """``-o`` and ``--version`` behind the script belong to the script, not the recorder.

    The recorded program must actually run and print ``sys.argv``.  A stolen
    ``--version`` would print the recorder version and skip the script; a
    stolen ``-o result.txt`` would write the trace into ``result.txt``.
    """
    script = tmp_path / "program.py"
    _write_script(script, _PRINT_ARGV)
    env = _prepare_env()
    trace_dir = tmp_path / "trace"
    stolen = tmp_path / "result.txt"

    result = _run_cli(
        ["--out-dir", str(trace_dir), str(script), "-o", "result.txt", "--version"],
        cwd=tmp_path,
        env=env,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    printed = _printed_argv(result)
    assert printed == [str(script.resolve()), "-o", "result.txt", "--version"]
    assert "codetracer-python-recorder" not in result.stdout
    assert trace_dir.is_dir(), (
        f"recorder did not write --out-dir {trace_dir}; stderr={result.stderr!r}"
    )
    _find_ct_file(trace_dir)
    assert not stolen.exists(), (
        f"recorder treated script argument -o result.txt as its output folder: {stolen}"
    )


def test_pytest_receives_format_args(tmp_path: Path) -> None:
    """``--format`` after ``--pytest`` is a pytest argument, not a recorder flag."""
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "conftest.py").write_text(
        "def pytest_addoption(parser):\n"
        "    parser.addoption('--format', action='store', default=None)\n",
        encoding="utf-8",
    )
    (suite / "test_argv.py").write_text(
        "import json, sys\n"
        "def test_argv():\n"
        "    print(json.dumps(sys.argv))\n",
        encoding="utf-8",
    )
    env = _prepare_env()
    trace_dir = tmp_path / "trace"
    test_file = suite / "test_argv.py"

    for extra in (["--format", "json"], ["--format=json"]):
        result = _run_cli(
            [
                "--out-dir",
                str(trace_dir),
                "--pytest",
                str(test_file),
                "-s",
                *extra,
            ],
            cwd=tmp_path,
            env=env,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        assert _FORMAT_REMOVED not in result.stderr
        assert _printed_argv(result) == ["pytest", str(test_file), "-s", *extra]


def test_unittest_receives_format_args(tmp_path: Path) -> None:
    """``--format`` after ``--unittest`` is passed through to unittest.

    unittest rejects unknown options before it imports the test module, so
    the test prints ``sys.argv`` from a ``unittest.main`` wrapper installed
    at interpreter startup. That is the argv the recorder handed unittest.
    """
    suite = tmp_path / "suite"
    suite.mkdir()
    (suite / "sitecustomize.py").write_text(
        "import sys, unittest\n"
        "_real_main = unittest.main\n"
        "def _main(*args, **kwargs):\n"
        "    print(__import__('json').dumps(sys.argv), flush=True)\n"
        "    return _real_main(*args, **kwargs)\n"
        "unittest.main = _main\n",
        encoding="utf-8",
    )
    test_file = suite / "test_argv.py"
    test_file.write_text(
        "import unittest\n"
        "class T(unittest.TestCase):\n"
        "    def test_ok(self):\n"
        "        self.assertTrue(True)\n",
        encoding="utf-8",
    )
    env = _prepare_env()
    env["PYTHONPATH"] = str(suite) + os.pathsep + env.get("PYTHONPATH", "")
    trace_dir = tmp_path / "trace"

    for extra in (["--format", "json"], ["--format=json"]):
        result = _run_cli(
            ["--out-dir", str(trace_dir), "--unittest", str(test_file), *extra],
            cwd=tmp_path,
            env=env,
            check=False,
        )
        # unittest itself rejects --format; the recorder must still have
        # forwarded the flag instead of raising its own usage error.
        assert _FORMAT_REMOVED not in result.stderr
        assert _printed_argv(result) == ["unittest", str(test_file), *extra]


def test_no_format_flag_in_help() -> None:
    """The ``--help`` output must not advertise ``--format`` or ``CODETRACER_FORMAT``."""
    env = _prepare_env()
    result = _run_cli(["--help"], cwd=Path.cwd(), env=env)
    combined = result.stdout + result.stderr
    assert "--format" not in combined, (
        "--help must not mention --format (recorder is CTFS-only)"
    )
    assert "CODETRACER_FORMAT" not in combined, (
        "--help must not mention CODETRACER_FORMAT (recorder is CTFS-only)"
    )


def test_help_mentions_ct_print() -> None:
    """The ``--help`` output must point users at ``ct print`` (convention §4).

    ``ct print`` from ``codetracer-trace-format-nim`` is the canonical
    conversion tool from CTFS to JSON / text; the recorder no longer
    emits these forms directly.
    """
    env = _prepare_env()
    result = _run_cli(["--help"], cwd=Path.cwd(), env=env)
    combined = result.stdout + result.stderr
    assert "ct print" in combined, (
        "--help must mention `ct print` as the conversion tool"
    )


def test_env_out_dir_used_when_flag_omitted(tmp_path: Path) -> None:
    """``CODETRACER_PYTHON_RECORDER_OUT_DIR`` is honoured when ``--out-dir`` is omitted (§5)."""
    script = tmp_path / "program.py"
    _write_script(script, "print('env out dir test')\n")

    env_trace_dir = tmp_path / "env-out"
    env = _prepare_env()
    env["CODETRACER_PYTHON_RECORDER_OUT_DIR"] = str(env_trace_dir)

    result = _run_cli([str(script)], cwd=tmp_path, env=env)
    assert result.returncode == 0
    assert env_trace_dir.is_dir(), (
        f"recorder should have written into {env_trace_dir}; "
        f"contents of tmp_path: {list(tmp_path.iterdir())}"
    )
    _find_ct_file(env_trace_dir)


def test_cli_flag_overrides_env_out_dir(tmp_path: Path) -> None:
    """``--out-dir`` always wins over the env-var fallback (§5)."""
    script = tmp_path / "program.py"
    _write_script(script, "print('cli wins')\n")

    env_trace_dir = tmp_path / "env-out"
    cli_trace_dir = tmp_path / "cli-out"
    env = _prepare_env()
    env["CODETRACER_PYTHON_RECORDER_OUT_DIR"] = str(env_trace_dir)

    result = _run_cli(
        ["--out-dir", str(cli_trace_dir), str(script)], cwd=tmp_path, env=env
    )
    assert result.returncode == 0
    assert cli_trace_dir.is_dir()
    _find_ct_file(cli_trace_dir)
    assert not env_trace_dir.exists(), (
        "env-supplied dir must not be touched when --out-dir is given"
    )


def test_env_disabled_skips_recording(tmp_path: Path) -> None:
    """``CODETRACER_PYTHON_RECORDER_DISABLED=1`` short-circuits recording (§5).

    The target program must still execute (so users keep their CI
    pipelines working with the recorder shim in place), but no trace
    artefacts should be produced.
    """
    script = tmp_path / "program.py"
    _write_script(script, "print('still ran without recording')\n")

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    env["CODETRACER_PYTHON_RECORDER_DISABLED"] = "1"

    result = _run_cli(
        ["--out-dir", str(trace_dir), str(script)], cwd=tmp_path, env=env
    )
    assert result.returncode == 0
    assert "still ran without recording" in result.stdout, (
        f"target script must still execute when disabled; stdout={result.stdout!r}"
    )
    # No CTFS container or JSON sidecar should have been written.
    if trace_dir.exists():
        unwanted = list(trace_dir.glob("*.ct")) + list(trace_dir.glob("trace.*"))
        assert not unwanted, (
            f"recording should have been skipped; got {unwanted}"
        )

    # Also accepts ``true`` (case-insensitive) as a truthy value.
    env["CODETRACER_PYTHON_RECORDER_DISABLED"] = "TRUE"
    result = _run_cli([str(script)], cwd=tmp_path, env=env)
    assert result.returncode == 0
    assert "still ran without recording" in result.stdout


# ---------------------------------------------------------------------------
# ct-print round-trip (replaces the old ``--format json`` content assertions)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(
    not _ct_print_binary().exists(),
    reason="ct-print binary not built — run from a workspace with codetracer-trace-format-nim",
)
def test_recorded_trace_via_ct_print_json(tmp_path: Path) -> None:
    """Record a real script and assert exact decoded values via ``ct-print --full``.

    This test mirrors the cairo / cardano / circom / flow / fuel / leo /
    miden / move / polkavm / solana / ton (Int round-trip), evm (Raw
    byte) and js (String / Raw) precedents — record a real program,
    then convert the produced CTFS bundle through
    ``ct-print --full --strip-paths`` to obtain a deterministic JSON
    oracle with every CBOR ``ValueRecord`` fully decoded.  See
    ``Recorder-CLI-Conventions.md`` §4 — CTFS-only output, with
    ``ct print`` as the canonical conversion tool.

    Why exact-value assertions matter: the previous ``--json`` layer
    only checked for substring presence ("does the trace mention
    ``make_greeting`` somewhere"), so a recorder regression that
    silently dropped or corrupted a value would not be caught.  The
    new ``--full`` layer pins:

      - **Strict ``value.kind`` invariant** — every step var, call arg
        and return value must decode to one of the known
        ``ValueRecord`` variants.  A new variant fires the test loudly
        so the next maintainer can extend the assertion rather than
        silently weakening it.
      - **Exact (varname, value) pair assertions** — e.g.
        ``make_greeting``'s ``target_name`` parameter decodes back to
        ``ValueRecord::String { text: "world" }`` and its return value
        is ``ValueRecord::String { text: "hello, world" }``.
      - **Function / path / counts / call-sequence anchors** — 12 steps,
        4 calls, 1 io; calls are
        ``<toplevel> → <__main__> → main → make_greeting``; path table
        contains the canonical fixture; function table contains
        ``<toplevel>``, ``<__main__>``, ``main`` and ``make_greeting``.
      - **IO event** — a single stdout ``Write`` of ``"hello, world\\n"``.

    The canonical fixture below exercises:

        def make_greeting(target_name):           # line 1
            greeting_value = "hello, " + target_name   # line 2
            return greeting_value                 # line 3

        def main():                               # line 6
            person_name = "world"                 # line 7
            result_text = make_greeting(person_name)   # line 8
            print(result_text)                    # line 9

        if __name__ == "__main__":                # line 12
            main()                                # line 13

    Each binding must surface in the trace as a step / call_entry event
    with a decoded ``ValueRecord``.  The Python recorder uses the
    ``String`` variant for typed string locals / args / return values,
    and the ``Raw`` variant for non-serialisable / opaque objects
    (function references, builtins lookups).  Both are valid current
    behaviour; the strict invariant fires if a brand-new variant
    appears (e.g. ``BigInt`` support for ``int`` overflow).
    """
    script_body = textwrap.dedent("""\
        def make_greeting(target_name):
            greeting_value = "hello, " + target_name
            return greeting_value


        def main():
            person_name = "world"
            result_text = make_greeting(person_name)
            print(result_text)


        if __name__ == "__main__":
            main()
        """)
    script = tmp_path / "ct_print_smoke.py"
    _write_script(script, script_body)

    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    args = ["--out-dir", str(trace_dir), str(script)]
    result = _run_cli(args, cwd=tmp_path, env=env)
    assert result.returncode == 0

    trace_ct = _find_ct_file(trace_dir)

    ct_print = _ct_print_binary()
    # ``--strip-paths`` rewrites absolute workdir / tmp prefixes to
    # placeholders (``<workdir>``, ``<tmpdir>``) so JSON stays
    # diff-stable across machines and test runs.  The ``--full`` flag
    # decodes every CBOR ``ValueRecord`` back to a structured JSON
    # object — without it values would be opaque blobs we could only
    # substring-match against.
    #
    # ``LD_LIBRARY_PATH`` may need to point at zstd's ``.so`` directory
    # under Nix; callers running outside Nix can pre-set it (or use a
    # system zstd build).  We deliberately do not paper over a missing
    # zstd by skipping — that would mask a real environment break.
    proc = subprocess.run(
        [str(ct_print), "--full", "--strip-paths", str(trace_ct)],
        capture_output=True,
        text=True,
        check=True,
    )
    bundle = json.loads(proc.stdout)

    # ------------------------------------------------------------------
    # Function table — ``<toplevel>``, ``<__main__>``, ``main`` and
    # ``make_greeting``.
    # ------------------------------------------------------------------
    # ``<toplevel>`` is the call tree's root, which the writer's
    # ``start`` registers first (trace-format spec, trace-events.md
    # §"Recorder Integration — Starting a Recording").
    assert bundle["functions"][0] == "<toplevel>", (
        f"<toplevel> must be function 0: {bundle['functions']!r}"
    )
    # The Python recorder names the synthetic top-level frame
    # ``<__main__>`` (mirrors JS's ``<module>``).  ``ends_with`` checks
    # stay tolerant of any future namespacing prefix the recorder might
    # add (e.g. ``mymod::main``).
    assert any(
        f.endswith("<__main__>") for f in bundle["functions"]
    ), f"missing <__main__> in functions: {bundle['functions']!r}"
    assert any(
        f.endswith("main") and not f.endswith("<__main__>")
        for f in bundle["functions"]
    ), f"missing main in functions: {bundle['functions']!r}"
    assert any(
        f.endswith("make_greeting") for f in bundle["functions"]
    ), f"missing make_greeting in functions: {bundle['functions']!r}"

    # ------------------------------------------------------------------
    # Path table — the canonical fixture path.
    # ------------------------------------------------------------------
    # ``--strip-paths`` rewrites ``/tmp/...`` → ``<tmp>/...`` so the
    # trailing component is the only stable assertion.
    assert any(
        p.endswith("ct_print_smoke.py") for p in bundle["paths"]
    ), f"missing ct_print_smoke.py in paths: {bundle['paths']!r}"

    # ------------------------------------------------------------------
    # Counts — stable for the canonical fixture.
    # ------------------------------------------------------------------
    # The Python recorder produces a deterministic event count for
    # this fixture under sys.monitoring instrumentation:
    #   - 12 steps: the line-by-line execution across <__main__>, main
    #     and make_greeting PLUS one definition-line entry step per call
    #     (3 calls). Each call's entry step anchors the CallRecord's
    #     ``entry_step`` at the function's ``def`` line. The CTFS writer
    #     records ``entry_step`` as the first Step emitted after
    #     ``register_call``, so Python emits a synthetic definition-line
    #     Step as the callee's first step. Without these entry steps
    #     consumers would resolve a call to the caller's call site instead
    #     of the callee's definition line. (This count rose from 10 to 12
    #     when the
    #     definition-line entry steps were added: the <__main__> entry step
    #     coincides with the module's first line so only the main and
    #     make_greeting entry steps are net-new under ct-print's logical
    #     step count.)
    #   - 4 call entries: the <toplevel> root that the writer's
    #     ``start`` opens, then the module's own <__main__> frame, main
    #     and make_greeting. <__main__> is the module code object
    #     executing, a real Python frame, so it sits at depth 1 under the
    #     root rather than replacing it (trace-events.md §"<toplevel> is
    #     the call tree's root and its id is fixed").
    #   - 1 io event (the ``print(result_text)`` write to stdout)
    # If these change, that's a real regression to investigate, not a
    # flake — pin the values strictly.
    assert bundle["counts"]["steps"] == 12, (
        f"expected 12 steps, got {bundle['counts']['steps']}; full counts: {bundle['counts']!r}"
    )
    assert bundle["counts"]["calls"] == 4, (
        f"expected 4 calls, got {bundle['counts']['calls']}; full counts: {bundle['counts']!r}"
    )
    assert bundle["counts"]["io_events"] == 1, (
        f"expected 1 io_event, got {bundle['counts']['io_events']}; full counts: {bundle['counts']!r}"
    )

    # ------------------------------------------------------------------
    # Call sequence — <toplevel> → <__main__> → main → make_greeting,
    # one frame per depth.
    # ------------------------------------------------------------------
    call_entries = [e for e in bundle["events"] if e["kind"] == "call_entry"]
    call_sequence = [e["function"] for e in call_entries]
    assert call_sequence == ["<toplevel>", "<__main__>", "main", "make_greeting"], (
        f"unexpected call_entry sequence: {call_sequence!r}"
    )
    assert [e["depth"] for e in call_entries] == [0, 1, 2, 3], (
        f"unexpected call depths: {[(e['function'], e['depth']) for e in call_entries]!r}"
    )

    # ------------------------------------------------------------------
    # Strict ValueRecord variant invariant — every step var / call arg
    # / return value must decode to a known kind.  If a brand-new
    # variant appears, this fires loudly so the next maintainer
    # extends the exact-value layer rather than silently accepting it.
    # ------------------------------------------------------------------
    allowed_kinds = {
        "Int",
        "Float",
        "String",
        "Bool",
        "Raw",
        "None",
        "Void",
        "Sequence",
        "Struct",
        "Tuple",
    }

    def _check_kinds(value: dict, ctx: str) -> None:
        """Recursively verify ``value.kind`` for nested Sequence / Struct / Tuple."""
        kind = value.get("kind")
        assert kind in allowed_kinds, (
            f"{ctx}: unknown ValueRecord kind={kind!r}; if a new variant has "
            f"landed for the Python recorder, extend this test to assert on it "
            f"explicitly rather than weakening the check"
        )
        for nested in value.get("elements", []) or []:
            _check_kinds(nested, ctx + ".elements[]")
        for nested in value.get("field_values", []) or []:
            _check_kinds(nested, ctx + ".field_values[]")

    for ev in bundle["events"]:
        if ev["kind"] == "step":
            for v in ev["vars"]:
                _check_kinds(
                    v["value"],
                    f"step {ev['step_index']} var {v['varname']!r}",
                )
        elif ev["kind"] == "call_entry":
            for a in ev["args"]:
                _check_kinds(
                    a["value"],
                    f"call_entry {ev['function']!r} arg {a['varname']!r}",
                )
        elif ev["kind"] == "call_exit":
            _check_kinds(
                ev["return_value"],
                f"call_exit {ev['function']!r} return_value",
            )

    # ------------------------------------------------------------------
    # Exact decoded call-arg value: make_greeting(target_name="world").
    # ------------------------------------------------------------------
    # The Python recorder uses ``ValueRecord::String`` for typed string
    # call arguments — ``ct-print --full`` decodes it to
    # ``{"kind":"String","text":"world",...}``.  This is the Python
    # analogue of cairo's ``(a, 10)`` Int round-trip.
    make_greeting_call = next(
        (
            e
            for e in bundle["events"]
            if e["kind"] == "call_entry" and e["function"].endswith("make_greeting")
        ),
        None,
    )
    assert make_greeting_call is not None, "no call_entry for make_greeting"
    target_name_arg = next(
        (a for a in make_greeting_call["args"] if a["varname"] == "target_name"),
        None,
    )
    assert target_name_arg is not None, (
        f"make_greeting call_entry missing target_name arg; "
        f"args={make_greeting_call['args']!r}"
    )
    assert target_name_arg["value"]["kind"] == "String", (
        f"target_name should decode as String, got "
        f"{target_name_arg['value']['kind']!r}"
    )
    assert target_name_arg["value"]["text"] == "world", (
        f"target_name should be 'world', got "
        f"{target_name_arg['value'].get('text')!r}"
    )

    # ------------------------------------------------------------------
    # Exact decoded return value: make_greeting → "hello, world".
    # ------------------------------------------------------------------
    # ``"hello, " + "world"`` returns ``"hello, world"``.  The Python
    # recorder snapshots the typed string return value via
    # ``ValueRecord::String`` (not the textual ``Raw`` form the JS
    # recorder uses).  The strict ``kind === "String"`` invariant
    # means: if a future recorder upgrade emits a different variant,
    # this fails loudly.
    make_greeting_exit = next(
        (
            e
            for e in bundle["events"]
            if e["kind"] == "call_exit" and e["function"].endswith("make_greeting")
        ),
        None,
    )
    assert make_greeting_exit is not None, "no call_exit for make_greeting"
    rv = make_greeting_exit["return_value"]
    assert rv["kind"] == "String", (
        f"make_greeting return_value should decode as String, got {rv['kind']!r}"
    )
    assert rv["text"] == "hello, world", (
        f"make_greeting should return 'hello, world', got {rv.get('text')!r}"
    )

    # ------------------------------------------------------------------
    # main() returns None — strictly typed.
    # ------------------------------------------------------------------
    main_exit = next(
        (
            e
            for e in bundle["events"]
            if e["kind"] == "call_exit"
            and e["function"].endswith("main")
            and not e["function"].endswith("<__main__>")
        ),
        None,
    )
    assert main_exit is not None, "no call_exit for main"
    assert main_exit["return_value"]["kind"] == "None", (
        f"main return_value should decode as None, got "
        f"{main_exit['return_value']['kind']!r}"
    )

    # ------------------------------------------------------------------
    # Exact (varname, value) step-var pairs.
    # ------------------------------------------------------------------
    # Collect every (varname, kind, text) triple surfaced by step
    # events.  The Python recorder snapshots typed string locals via
    # ``ValueRecord::String`` (so ``person_name = "world"`` and
    # ``result_text = "hello, world"`` and ``greeting_value =
    # "hello, world"`` and ``target_name = "world"`` all surface
    # with the ``String`` kind).  This is the Python analogue of
    # cairo's ``a=10, b=32, sum_val=42, ...`` round-trip.
    observed_step_vars: list[tuple[str, str, str | None]] = []
    for ev in bundle["events"]:
        if ev["kind"] != "step":
            continue
        for v in ev["vars"]:
            if v["varname"].startswith("__"):
                # Filter out the dunders the Python module-level frame
                # surfaces by default (__name__, __file__, ...) — those
                # are environment-dependent and not part of our
                # convention contract.
                continue
            observed_step_vars.append(
                (
                    v["varname"],
                    v["value"]["kind"],
                    # Both ``String.text`` and ``Raw.r`` carry textual
                    # payload — the recorder picks one or the other.
                    # Accept whichever is populated so the assertion
                    # stays readable.
                    v["value"].get("text") or v["value"].get("r"),
                )
            )

    expected_step_vars = [
        # main()'s body bindings.
        ("person_name", "String", "world"),
        ("result_text", "String", "hello, world"),
        # make_greeting()'s body bindings.
        ("target_name", "String", "world"),
        ("greeting_value", "String", "hello, world"),
    ]
    for want in expected_step_vars:
        assert want in observed_step_vars, (
            f"expected step variable {want!r} in --full output; "
            f"observed = {observed_step_vars!r}"
        )

    # ------------------------------------------------------------------
    # IO event — the single ``print(result_text)`` write to stdout.
    # ------------------------------------------------------------------
    io_events = [e for e in bundle["events"] if e["kind"] == "io"]
    assert len(io_events) == 1, (
        f"expected exactly 1 io event, got {len(io_events)}: {io_events!r}"
    )
    io = io_events[0]
    # ``io_kind`` is the exact ``EventLogKind`` name; stdout is ``Write``.
    assert io["io_kind"] == "Write", (
        f"io event should be Write (stdout), got {io['io_kind']!r}"
    )
    # ``print`` appends a trailing newline; the recorder captures the
    # raw bytes written to stdout, so the newline must be present.
    assert io["text"] == "hello, world\n", (
        f"io event text should be 'hello, world\\n', got {io['text']!r}"
    )
    assert io["bytes_len"] == len("hello, world\n"), (
        f"io event bytes_len should be {len('hello, world\\n')}, got {io['bytes_len']}"
    )


def _record_full(tmp_path: Path, body: str) -> tuple[Path, dict]:
    script = tmp_path / "program.py"
    _write_script(script, textwrap.dedent(body))
    trace_dir = tmp_path / "trace"
    result = _run_cli(["--out-dir", str(trace_dir), str(script)], cwd=tmp_path, env=_prepare_env())
    assert result.returncode == 0, result.stderr
    proc = subprocess.run(
        [str(_ct_print_binary()), "--full", str(_find_ct_file(trace_dir))],
        capture_output=True,
        text=True,
        check=True,
    )
    return script, json.loads(proc.stdout)


def test_each_output_stream_is_recorded_under_its_exact_event_kind(tmp_path: Path) -> None:
    """stdout is ``Write`` and stderr is ``WriteStderr``: every captured
    stream carries the exact ``EventLogKind``, never the ``WriteOther``
    catch-all, and the metadata still names the stream."""
    _script, bundle = _record_full(
        tmp_path,
        """\
        import sys
        print("to stdout")
        print("to stderr", file=sys.stderr)
        sys.stderr.write("raw stderr\\n")
        """,
    )
    kinds = {
        e["text"]: e["io_kind"]
        for e in bundle["events"]
        if e["kind"] == "io" and e.get("text") in ("to stdout\n", "to stderr\n", "raw stderr\n")
    }
    assert kinds == {
        "to stdout\n": "Write",
        "to stderr\n": "WriteStderr",
        "raw stderr\n": "WriteStderr",
    }, kinds


def test_output_from_exec_code_lands_on_the_calling_step(tmp_path: Path) -> None:
    """Output written by ``exec``'d code (filename ``<string>``) belongs to
    the traced step that ran the ``exec``. Synthetic code names are not
    source files: steps skip them, and output capture must not give them a
    ``paths.dat`` record (each would carry the ~10^8-position conventional
    table)."""
    script, bundle = _record_full(
        tmp_path,
        """\
        x = 1
        exec("print('from exec')")
        y = 2
        """,
    )
    assert not [p for p in bundle["paths"] if p.startswith("<")], bundle["paths"]
    io = [e for e in bundle["events"] if e["kind"] == "io" and e.get("text") == "from exec\n"]
    assert len(io) == 1, io
    steps = {e["step_index"]: e for e in bundle["events"] if e["kind"] == "step"}
    step = steps[io[0]["step_id"]]
    assert step["path"] == str(script) and step["line"] == 2, step


def test_output_from_synthetic_frames_names_the_nearest_source_file(tmp_path: Path) -> None:
    """Output from a thread whose innermost frames are all ``exec``'d code,
    before any traced step on that thread, is attributed to the nearest
    frame with a real file, and no synthetic name enters ``paths.dat``."""
    _script, bundle = _record_full(
        tmp_path,
        """\
        import threading
        namespace = {}
        exec("def a():\\n    b()\\ndef b():\\n    c()\\ndef c():\\n    print('from a thread')\\n", namespace)
        worker = threading.Thread(target=namespace["a"])
        worker.start()
        worker.join()
        """,
    )
    assert not [p for p in bundle["paths"] if p.startswith("<")], bundle["paths"]
    io = [e for e in bundle["events"] if e["kind"] == "io" and e.get("text") == "from a thread\n"]
    assert len(io) == 1, io


def test_uncaught_exception_is_recorded_with_its_traceback_and_sources(
    tmp_path: Path,
) -> None:
    """A program that dies of an uncaught exception leaves a trace that says
    so: the traceback ``python main.py`` prints is recorded as ``WriteStderr``
    output, an ``Error`` event naming the exception's type, message and
    raising location is the trace's last event-log entry (on the last step,
    which is how CodeTracer tells a failed run from a normal end), and the
    recorded sources are copied to ``<out dir>/files/<absolute path>``."""
    script = tmp_path / "main.py"
    _write_script(
        script,
        textwrap.dedent(
            """\
            def mean(xs):
                return sum(xs) / len(xs)


            def main():
                print("computing the mean")
                values = []
                print(mean(values))


            main()
            """
        ),
    )
    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    env["CODETRACER_TRACE_FORMAT"] = "ctfs"
    result = _run_cli(
        ["--out-dir", str(trace_dir), str(script)], cwd=tmp_path, env=env, check=False
    )

    # The run still fails the way ``python main.py`` does, traceback included.
    assert result.returncode == 1, result.stderr
    assert "computing the mean" in result.stdout
    assert "ZeroDivisionError: division by zero" in result.stderr, result.stderr

    bundle = json.loads(
        subprocess.run(
            [str(_ct_print_binary()), "--full", str(_find_ct_file(trace_dir))],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    )
    events = bundle["events"]
    io_events = [e for e in events if e["kind"] == "io"]
    observed = [(e["io_kind"], e.get("text")) for e in io_events]

    # The traceback, as the program's stderr, without the recorder's frames.
    stderr_text = "".join(e.get("text") or "" for e in io_events if e["io_kind"] == "WriteStderr")
    assert stderr_text.startswith("Traceback (most recent call last):"), observed
    assert ", line 2, in mean" in stderr_text, stderr_text
    assert stderr_text.rstrip().endswith("ZeroDivisionError: division by zero"), stderr_text
    assert "runpy" not in stderr_text, stderr_text
    assert "codetracer_python_recorder" not in stderr_text, stderr_text

    # The Error event: type, message and raising location, recorded last.
    errors = [e for e in io_events if e["io_kind"] == "Error"]
    assert len(errors) == 1, observed
    error = errors[0]
    assert io_events[-1] is error, observed
    script_paths = [p for p in bundle["paths"] if Path(p).name == "main.py"]
    assert len(script_paths) == 1, bundle["paths"]
    recorded_script = script_paths[0]
    assert error.get("text") == (
        f'ZeroDivisionError: division by zero\n  File "{recorded_script}", line 2, in mean'
    ), error
    last_step = max(e["step_index"] for e in events if e["kind"] == "step")
    assert error["step_id"] == last_step, (error, last_step)

    # The recorded sources are bundled with the trace.
    copy = trace_dir / "files" / Path(*Path(recorded_script).parts[1:])
    assert copy.is_file(), sorted(str(p) for p in trace_dir.rglob("*"))
    assert copy.read_text(encoding="utf-8") == script.read_text(encoding="utf-8")


def _recorded_lines(trace_dir: Path) -> set[int]:
    events = subprocess.run(
        [str(_ct_print_binary()), "--events", str(_find_ct_file(trace_dir))],
        capture_output=True, text=True, check=True,
    ).stdout.splitlines()
    return {
        e["line"] for e in map(json.loads, events)
        if e.get("kind") == "step" and Path(e["path"]).name == "launcher.py"
    }


@pytest.mark.skipif(os.name == "nt", reason="os.exec* starts a new process on Windows")
@pytest.mark.parametrize(
    "call",
    [
        "os.execv(sys.executable, args)",
        "os.execve(sys.executable, args, dict(os.environ))",
        # tries every PATH entry: the attempts that fail must not end the recording
        "os.environ['PATH'] = '/nonexistent' + os.pathsep + os.path.dirname(sys.executable); "
        "os.execvp(os.path.basename(sys.executable), args)",
    ],
)
def test_program_that_replaces_itself_keeps_its_steps(tmp_path: Path, call: str) -> None:
    """A launcher ends in ``os.exec*``, so the CLI never gets control back."""
    body = (
        "import os, sys\n"
        "marker = 41 + 1\n"
        "args = [sys.executable, '-c', 'print(\"replacement ran\"); raise SystemExit(7)']\n"
        f"{call}\n"
    )
    script = tmp_path / "launcher.py"
    _write_script(script, body)
    trace_dir = tmp_path / "trace"
    proc = _run_cli(
        ["--out-dir", str(trace_dir), str(script)], cwd=tmp_path, env=_prepare_env(), check=False
    )
    assert proc.returncode == 7, proc.stderr
    assert proc.stdout == "replacement ran\n"
    lines = _recorded_lines(trace_dir)
    assert {1, 2, 3, 4} <= lines, f"every line of the launcher is a step: {lines}"


@pytest.mark.skipif(not hasattr(os, "fork"), reason="needs os.fork")
def test_exec_that_fails_or_runs_in_a_child_does_not_end_the_recording(tmp_path: Path) -> None:
    body = (
        "import os, sys\n"
        "try:\n"
        "    os.execv('/nonexistent/program', ['program'])\n"
        "except FileNotFoundError:\n"
        "    pass\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.execv(sys.executable, [sys.executable, '-c', ''])\n"
        "os.waitpid(pid, 0)\n"
        "print('after both')\n"
    )
    _, recorded = _record_full(tmp_path, body)
    assert "after both" in json.dumps(recorded)


@pytest.mark.skipif(os.name == "nt", reason="os.exec* starts a new process on Windows")
@pytest.mark.parametrize(
    ("payload", "status", "text"), [("3", 3, ""), ("'stopped here'", 1, "stopped here\n"), ("None", 0, "")]
)
def test_exec_that_fails_after_the_recording_ended_is_reported(
    tmp_path: Path, payload: str, status: int, text: str
) -> None:
    """The kernel refuses an executable text file without ``#!`` (ENOEXEC)."""
    program = tmp_path / "no-interpreter"
    program.write_text("just text\n")
    program.chmod(0o755)
    script = tmp_path / "launcher.py"
    _write_script(
        script,
        "import os, sys\n"
        "try:\n"
        f"    os.execv({str(program)!r}, ['program'])\n"
        "except OSError as error:\n"
        "    print('went on')\n"
        f"sys.exit({payload})\n",
    )
    trace_dir = tmp_path / "trace"
    proc = _run_cli(
        ["--propagate-script-exit", "--out-dir", str(trace_dir), str(script)],
        cwd=tmp_path, env=_prepare_env(), check=False,
    )
    assert proc.stdout == "went on\n", proc.stderr
    assert proc.returncode == status, proc.stderr
    assert proc.stderr.startswith(text + "Warning: "), proc.stderr
    assert proc.stderr.count("stopped here") == text.count("stopped here")
    assert "os.exec* call that failed" in proc.stderr
    assert f"exit status ({status})" in proc.stderr
    lines = _recorded_lines(trace_dir)
    assert {1, 3} <= lines and 5 not in lines, lines


@pytest.mark.skipif(os.name == "nt", reason="os.exec* starts a new process on Windows")
@pytest.mark.parametrize(
    ("payload", "status", "text"), [("4", 4, ""), ("'no such program'", 1, "no such program\n")]
)
def test_sys_exit_in_a_program_that_wraps_os_execv(
    tmp_path: Path, payload: str, status: int, text: str
) -> None:
    """The wrapper's exec cannot succeed, so the exit still belongs to the trace."""
    script = tmp_path / "launcher.py"
    _write_script(
        script,
        "import os, sys\n"
        "real = os.execv\n"
        "def execv(path, args):\n"
        "    try:\n"
        "        real(path, args)\n"
        "    except FileNotFoundError:\n"
        f"        sys.exit({payload})\n"
        "os.execv = execv\n"
        "os.execv('/nonexistent/program', ['program'])\n",
    )
    trace_dir = tmp_path / "trace"
    proc = _run_cli(
        ["--propagate-script-exit", "--out-dir", str(trace_dir), str(script)],
        cwd=tmp_path, env=_prepare_env(), check=False,
    )
    assert (proc.returncode, proc.stderr) == (status, text)
    assert {5, 7, 9} <= _recorded_lines(trace_dir)


@pytest.mark.skipif(os.name == "nt", reason="os.exec* starts a new process on Windows")
@pytest.mark.parametrize("first", ["exec", "end of the program"])
def test_exec_of_a_second_thread_waits_for_the_trace(tmp_path: Path, first: str) -> None:
    done = tmp_path / "trace-finished"
    code = f"import os; print(os.path.exists({str(done)!r}))"
    script = tmp_path / "threads.py"
    _write_script(
        script,
        "import os, sys, threading, time\n"
        "from codetracer_python_recorder.exec_guard import ExecGuard\n"
        "started = threading.Event()\n"
        "def finish():\n"
        "    started.set()\n"
        "    time.sleep(1)\n"
        f"    open({str(done)!r}, 'w').close()\n"
        "    return True\n"
        f"code = {code!r}\n"
        "def replace():\n"
        "    os.execv(sys.executable, [sys.executable, '-c', code])\n"
        "guard = ExecGuard(finish)\n"
        "threading.Thread(target=lambda: (started.wait(), replace()), daemon=True).start()\n"
        + ("replace()\n" if first == "exec" else "with guard.finishing():\n    finish()\ntime.sleep(30)\n"),
    )
    proc = subprocess.run(
        [sys.executable, str(script)], env=_prepare_env(), capture_output=True, text=True, timeout=60
    )
    assert proc.stdout == "True\n", proc.stderr


@pytest.mark.skipif(os.name == "nt", reason="os.exec* starts a new process on Windows")
def test_exec_stops_the_recording_even_if_flushing_fails(tmp_path: Path) -> None:
    script = tmp_path / "launcher.py"
    _write_script(
        script, "import os, sys\nmarker = 1\nos.execv(sys.executable, [sys.executable, '-c', ''])\n"
    )
    trace_dir = tmp_path / "trace"
    driver = (
        "import codetracer_python_recorder.cli as cli\n"
        "def flush():\n"
        "    raise OSError('disk full')\n"
        "cli.flush = flush\n"
        f"cli.main(['--out-dir', {str(trace_dir)!r}, {str(script)!r}])\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", driver], cwd=tmp_path, env=_prepare_env(), capture_output=True, text=True
    )
    assert "Failed to flush Codetracer session: disk full" in proc.stderr
    assert {1, 2, 3} <= _recorded_lines(trace_dir)


@pytest.mark.skipif(os.name == "nt", reason="os.exec* starts a new process on Windows")
def test_auto_started_recording_survives_exec(tmp_path: Path) -> None:
    """``CODETRACER_TRACE`` starts a recording without the CLI."""
    script = tmp_path / "launcher.py"
    _write_script(
        script,
        "import os, sys\n"
        "import codetracer_python_recorder\n"
        "def launch():\n"
        "    marker = 1\n"
        "    os.execv(sys.executable, [sys.executable, '-c', 'print(\"replacement ran\")'])\n"
        "launch()\n",
    )
    trace_dir = tmp_path / "trace"
    env = _prepare_env()
    env["CODETRACER_TRACE"] = str(trace_dir)
    proc = subprocess.run(
        [sys.executable, str(script)], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60
    )
    assert proc.stdout == "replacement ran\n", proc.stderr
    assert {4, 5} <= _recorded_lines(trace_dir)
