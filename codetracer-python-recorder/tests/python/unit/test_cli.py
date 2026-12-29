"""Unit tests for the recorder CLI helpers."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from codetracer_python_recorder import formats
from codetracer_python_recorder.cli import (
    ENV_DISABLED,
    ENV_OUT_DIR,
    _parse_args,
    recording_disabled,
    resolve_out_dir,
)

# ``sys.exit`` payloads whose process status and stderr ``python script.py``
# defines, and which the recorder CLI must match.  See
# https://docs.python.org/3/library/sys.html#sys.exit
_SYS_EXIT_SCRIPTS: tuple[tuple[str, str], ...] = (
    ("no_argument", "import sys\nsys.exit()\n"),
    ("none", "import sys\nsys.exit(None)\n"),
    ("zero", "import sys\nsys.exit(0)\n"),
    ("three", "import sys\nsys.exit(3)\n"),
    ("string", "import sys\nsys.exit('message')\n"),
    ("tuple", "import sys\nsys.exit((1, 2))\n"),
)


def _write_script(path: Path) -> None:
    path.write_text("print('cli test')\n", encoding="utf-8")


def test_parse_args_uses_defaults(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_OUT_DIR, raising=False)
    monkeypatch.chdir(tmp_path)
    script = Path("sample.py")
    _write_script(script)

    config = _parse_args([str(script)])

    assert config.script == script.resolve()
    assert config.script_args == []
    assert config.out_dir == (tmp_path / "trace-out").resolve()
    # Format is hard-pinned to CTFS per Recorder-CLI-Conventions.md §4.
    assert config.format == formats.DEFAULT_FORMAT
    assert config.format == "ctfs"
    assert config.activation_path == script.resolve()
    assert config.trace_filter == ()
    assert config.policy_overrides == {}


def test_parse_args_accepts_custom_out_dir(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)
    trace_dir = tmp_path / "custom-trace"

    config = _parse_args(["--out-dir", str(trace_dir), str(script)])

    assert config.out_dir == trace_dir.resolve()


def test_parse_args_rejects_format_flag(tmp_path: Path) -> None:
    """Per convention §4 the recorder is CTFS-only — `--format` must be rejected.

    This replaces the old ``test_parse_args_validates_format`` which
    asserted that ``--format yaml`` was rejected while ``--format json``
    or ``--format binary`` were accepted; under the new convention
    *all* ``--format`` invocations exit non-zero.
    """
    script = tmp_path / "main.py"
    _write_script(script)

    for value in ("json", "binary", "ctfs", "yaml"):
        with pytest.raises(SystemExit) as excinfo:
            _parse_args(["--format", value, str(script)])
        # argparse uses exit code 2 for usage errors.
        assert excinfo.value.code == 2

    # The combined `--format=value` form must also be rejected so users
    # can't sneak the flag in by collapsing the argv pair.
    with pytest.raises(SystemExit):
        _parse_args(["--format=json", str(script)])


_FORMAT_REMOVED = (
    "the --format flag has been removed: the recorder always writes CTFS. "
    "Use `ct print` to convert the trace to JSON or text."
)


@pytest.mark.parametrize(
    "argv_for",
    [
        lambda script: ["--format", "json", str(script)],
        lambda script: ["--format=json", str(script)],
        lambda script: ["--format", "json", "--", str(script)],
        lambda script: ["--format=json", "--", str(script)],
        lambda _script: ["--format", "json", "--pytest", "tests/x"],
        lambda _script: ["--format=json", "--pytest", "tests/x"],
        lambda _script: ["--format", "json", "--unittest", "discover"],
        lambda _script: ["--format=json", "--unittest", "discover"],
    ],
)
def test_parse_args_rejects_recorder_format_flag(
    tmp_path: Path, argv_for, capsys: pytest.CaptureFixture[str]
) -> None:
    """`--format` before the program target is still a recorder usage error."""
    script = tmp_path / "main.py"
    _write_script(script)

    with pytest.raises(SystemExit) as excinfo:
        _parse_args(argv_for(script))

    assert excinfo.value.code == 2
    assert _FORMAT_REMOVED in capsys.readouterr().err


@pytest.mark.parametrize(
    ("argv_for", "expected_attr", "expected_args"),
    [
        (
            lambda script: [str(script), "--format", "json"],
            "script_args",
            ["--format", "json"],
        ),
        (
            lambda script: [str(script), "--format=json"],
            "script_args",
            ["--format=json"],
        ),
        (
            lambda script: ["--", str(script), "--format", "json"],
            "script_args",
            ["--format", "json"],
        ),
        (
            lambda script: [str(script), "--", "--format=json"],
            "script_args",
            ["--format=json"],
        ),
        (
            lambda _script: ["--pytest", "tests/x", "--format", "json"],
            "pytest_args",
            ["tests/x", "--format", "json"],
        ),
        (
            lambda _script: ["--pytest", "tests/x", "--format=json"],
            "pytest_args",
            ["tests/x", "--format=json"],
        ),
        (
            lambda _script: ["--unittest", "discover", "--format", "json"],
            "unittest_args",
            ["discover", "--format", "json"],
        ),
        (
            lambda _script: ["--unittest", "discover", "--format=json"],
            "unittest_args",
            ["discover", "--format=json"],
        ),
    ],
)
def test_parse_args_leaves_program_format_flag(
    tmp_path: Path, argv_for, expected_attr: str, expected_args: list[str]
) -> None:
    """`--format` after the target belongs to the program, not the recorder."""
    script = tmp_path / "main.py"
    _write_script(script)

    config = _parse_args(argv_for(script))

    assert getattr(config, expected_attr) == expected_args


def test_parse_args_format_option_value_is_not_a_recorder_flag(tmp_path: Path) -> None:
    """A recorder option value of ``--format`` must not trip the removed-flag check.

    argparse keeps ``--out-dir=--format`` as a single token, so the value is
    consumed with the option and never appears in the unknown-argument
    remainder that marks the recorder/program border.
    """
    script = tmp_path / "main.py"
    _write_script(script)
    out_dir = tmp_path / "--format"

    config = _parse_args([f"--out-dir={out_dir}", str(script), "ok"])

    assert config.out_dir == out_dir.resolve()
    assert config.script_args == ["ok"]


def test_resolve_out_dir_prefers_cli_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CLI ``--out-dir`` always wins over the env-var fallback (§5)."""
    env_dir = tmp_path / "env-traces"
    cli_dir = tmp_path / "cli-traces"
    monkeypatch.setenv(ENV_OUT_DIR, str(env_dir))

    assert resolve_out_dir(cli_dir) == cli_dir.resolve()


def test_resolve_out_dir_uses_env_when_cli_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_dir = tmp_path / "env-traces"
    monkeypatch.setenv(ENV_OUT_DIR, str(env_dir))

    assert resolve_out_dir(None) == env_dir.resolve()


def test_resolve_out_dir_falls_back_to_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(ENV_OUT_DIR, raising=False)
    monkeypatch.chdir(tmp_path)

    assert resolve_out_dir(None) == (tmp_path / "trace-out").resolve()


def test_recording_disabled_env_var(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(ENV_DISABLED, raising=False)
    assert recording_disabled() is False

    for truthy in ("1", "true", "TRUE", "True"):
        monkeypatch.setenv(ENV_DISABLED, truthy)
        assert recording_disabled() is True, f"expected truthy for {truthy!r}"

    for falsy in ("0", "false", "no", "", "yes-please"):
        monkeypatch.setenv(ENV_DISABLED, falsy)
        assert recording_disabled() is False, f"expected falsy for {falsy!r}"


def test_parse_args_handles_activation_and_script_args(tmp_path: Path) -> None:
    script = tmp_path / "prog.py"
    _write_script(script)
    activation = tmp_path / "activation.py"
    _write_script(activation)

    config = _parse_args(
        [
            "--activation-path",
            str(activation),
            str(script),
            "--",
            "--flag",
            "value",
        ]
    )

    assert config.activation_path == activation.resolve()
    assert config.script_args == ["--flag", "value"]
    assert config.trace_filter == ()
    assert config.policy_overrides == {}


def test_parse_args_collects_policy_overrides(tmp_path: Path) -> None:
    script = tmp_path / "entry.py"
    _write_script(script)
    log_file = tmp_path / "logs" / "recorder.log"

    config = _parse_args(
        [
            "--on-recorder-error",
            "disable",
            "--require-trace",
            "--keep-partial-trace",
            "--log-level",
            "debug",
            "--log-file",
            str(log_file),
            "--json-errors",
            str(script),
        ]
    )

    assert config.policy_overrides == {
        "on_recorder_error": "disable",
        "require_trace": True,
        "keep_partial_trace": True,
        "log_level": "debug",
        "log_file": (tmp_path / "logs" / "recorder.log").resolve(),
        "json_errors": True,
    }


def test_parse_args_controls_io_capture(tmp_path: Path) -> None:
    script = tmp_path / "entry.py"
    _write_script(script)

    config = _parse_args(
        [
            "--io-capture",
            "off",
            str(script),
        ]
    )

    assert config.policy_overrides == {
        "io_capture_line_proxies": False,
        "io_capture_fd_fallback": False,
    }


def test_parse_args_collects_trace_filters(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)
    filter_a = tmp_path / "filters" / "default.toml"
    filter_a.parent.mkdir(parents=True, exist_ok=True)
    filter_a.write_text("# stub\n", encoding="utf-8")
    filter_b = tmp_path / "filters" / "override.toml"
    filter_b.write_text("# stub\n", encoding="utf-8")

    config = _parse_args(
        [
            "--trace-filter",
            str(filter_a),
            "--trace-filter",
            f"{filter_b}::{filter_a}",
            str(script),
        ]
    )

    assert config.trace_filter == (str(filter_a), f"{filter_b}::{filter_a}")


def test_parse_args_enables_io_capture_fd_mirroring(tmp_path: Path) -> None:
    script = tmp_path / "entry.py"
    _write_script(script)

    config = _parse_args(
        [
            "--io-capture",
            "proxies+fd",
            str(script),
        ]
    )

    assert config.policy_overrides == {
        "io_capture_line_proxies": True,
        "io_capture_fd_fallback": True,
    }


def test_parse_args_enables_module_name_from_globals(tmp_path: Path) -> None:
    script = tmp_path / "entry.py"
    _write_script(script)

    config = _parse_args(
        [
            "--module-name-from-globals",
            str(script),
        ]
    )

    assert config.policy_overrides == {
        "module_name_from_globals": True,
    }


def test_parse_args_disables_module_name_from_globals(tmp_path: Path) -> None:
    script = tmp_path / "entry.py"
    _write_script(script)

    config = _parse_args(
        [
            "--no-module-name-from-globals",
            str(script),
        ]
    )

    assert config.policy_overrides == {
        "module_name_from_globals": False,
    }


@pytest.mark.parametrize("framework", ["--pytest", "--unittest"])
def test_parse_args_accepts_colon_trace_filter_before_framework(framework: str) -> None:
    config = _parse_args(
        [
            "--trace-filter:a.toml",
            "--trace-filter",
            "b.toml",
            "--trace-filter:c.toml::d.toml",
            framework,
            "tests/x",
        ]
    )

    # Later filters override earlier ones, so the order is part of the contract.
    assert config.trace_filter == ("a.toml", "b.toml", "c.toml::d.toml")
    assert (config.pytest_args or config.unittest_args) == ["tests/x"]


def test_parse_args_accepts_colon_trace_filter_before_script(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args(["--trace-filter:C:\\filters\\a b.toml", str(script), "arg"])

    assert config.trace_filter == ("C:\\filters\\a b.toml",)
    assert config.script == script.resolve()
    assert config.script_args == ["arg"]


def test_parse_args_leaves_colon_trace_filter_after_target(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([str(script), "--trace-filter:mine"])
    assert config.trace_filter == ()
    assert config.script_args == ["--trace-filter:mine"]

    config = _parse_args(["--pytest", "tests/x", "--trace-filter:mine"])
    assert config.trace_filter == ()
    assert config.pytest_args == ["tests/x", "--trace-filter:mine"]


@pytest.mark.parametrize("framework", ["--pytest", "--unittest"])
@pytest.mark.parametrize("stray", ["--trace-filters=a.toml", "--tracefilter:a.toml", "a.toml"])
def test_parse_args_refuses_unknown_arguments_before_framework(
    framework: str, stray: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        _parse_args([stray, framework, "tests/x"])

    assert excinfo.value.code == 2
    assert stray in capsys.readouterr().err


# Recorder option spellings the CLI accepts before the script.  After the
# script path the same tokens belong to the program, even when the recorder
# has an option of that name.
_OUT_DIR_SPELLINGS: tuple[tuple[str, ...], ...] = (
    ("--out-dir", "{out}"),
    ("--out-dir={out}",),
    ("-o", "{out}"),
    ("-o{out}",),
)
_VALUELESS_RECORDER_OPTIONS: tuple[str, ...] = (
    "--require-trace",
    "--keep-partial-trace",
    "--json-errors",
    "--autoformat",
    "--no-autoformat",
    "--module-name-from-globals",
    "--no-module-name-from-globals",
    "--propagate-script-exit",
    "--no-propagate-script-exit",
    "--no-framework-filters",
)
_RECORDER_OPTIONS_AS_SCRIPT_ARGS: tuple[str, ...] = (
    "--out-dir",
    "-o",
    "--activation-path",
    "--trace-filter",
    "--trace-filter:mine",
    "--on-recorder-error",
    "--require-trace",
    "--keep-partial-trace",
    "--log-level",
    "--log-file",
    "--json-errors",
    "--io-capture",
    "--module-name-from-globals",
    "--no-module-name-from-globals",
    "--propagate-script-exit",
    "--no-propagate-script-exit",
    "--monitoring-tool-id",
    "--autoformat",
    "--no-autoformat",
    "--omniscient-db",
    "--pytest",
    "--unittest",
    "--no-framework-filters",
    "--version",
    "-V",
    "--help",
    "-h",
    "--format",
)


def _expand_out_dir_spelling(spelling: tuple[str, ...], out_dir: Path) -> list[str]:
    return [part.format(out=out_dir) for part in spelling]


@pytest.mark.parametrize("spelling", _OUT_DIR_SPELLINGS)
def test_parse_args_out_dir_spellings_before_script(
    tmp_path: Path, spelling: tuple[str, ...]
) -> None:
    """Each ``--out-dir`` / ``-o`` spelling before the script still names the trace folder."""
    script = tmp_path / "app.py"
    _write_script(script)
    trace_dir = tmp_path / "custom-trace"

    config = _parse_args([*_expand_out_dir_spelling(spelling, trace_dir), str(script)])

    assert config.out_dir == trace_dir.resolve()
    assert config.script == script.resolve()
    assert config.script_args == []


@pytest.mark.parametrize("spelling", _OUT_DIR_SPELLINGS)
def test_parse_args_out_dir_spellings_behind_script(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, spelling: tuple[str, ...]
) -> None:
    """Each ``--out-dir`` / ``-o`` spelling behind the script is a script argument."""
    monkeypatch.delenv(ENV_OUT_DIR, raising=False)
    monkeypatch.chdir(tmp_path)
    script = tmp_path / "app.py"
    _write_script(script)
    stolen = tmp_path / "result.txt"
    behind = _expand_out_dir_spelling(spelling, stolen)

    config = _parse_args([str(script), *behind])

    assert config.script == script.resolve()
    assert config.script_args == behind
    assert config.out_dir == (tmp_path / "trace-out").resolve()


def test_parse_args_trace_filter_colon_before_script(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args(["--trace-filter:filters.toml", str(script)])

    assert config.trace_filter == ("filters.toml",)
    assert config.script_args == []


def test_parse_args_trace_filter_colon_behind_script(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([str(script), "--trace-filter:filters.toml"])

    assert config.trace_filter == ()
    assert config.script_args == ["--trace-filter:filters.toml"]


@pytest.mark.parametrize("flag", _VALUELESS_RECORDER_OPTIONS)
def test_parse_args_valueless_option_before_script(tmp_path: Path, flag: str) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([flag, str(script)])

    assert config.script == script.resolve()
    assert config.script_args == []


@pytest.mark.parametrize("flag", _VALUELESS_RECORDER_OPTIONS)
def test_parse_args_valueless_option_behind_script(tmp_path: Path, flag: str) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([str(script), flag])

    assert config.script == script.resolve()
    assert config.script_args == [flag]


def test_parse_args_repeated_trace_filter_before_script(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args(["--trace-filter", "a.toml", "--trace-filter", "b.toml", str(script)])

    assert config.trace_filter == ("a.toml", "b.toml")
    assert config.script_args == []


def test_parse_args_repeated_trace_filter_behind_script(tmp_path: Path) -> None:
    script = tmp_path / "app.py"
    _write_script(script)
    behind = ["--trace-filter", "a.toml", "--trace-filter", "b.toml"]

    config = _parse_args([str(script), *behind])

    assert config.trace_filter == ()
    assert config.script_args == behind


@pytest.mark.parametrize("option", _RECORDER_OPTIONS_AS_SCRIPT_ARGS)
def test_parse_args_script_argument_equal_to_recorder_option(tmp_path: Path, option: str) -> None:
    """A script argument that equals a recorder option reaches the script unchanged."""
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([str(script), option, "payload"])

    assert config.script == script.resolve()
    assert config.script_args == [option, "payload"]
    assert config.pytest_args is None
    assert config.unittest_args is None


def test_parse_args_double_dash_before_script_keeps_following_tokens(tmp_path: Path) -> None:
    """``--`` directly before the script still starts the program; later tokens stay with it."""
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args(["--", str(script), "-o", "result.txt", "--version"])

    assert config.script == script.resolve()
    assert config.script_args == ["-o", "result.txt", "--version"]


def test_parse_args_double_dash_behind_script_is_stripped_and_rest_kept(tmp_path: Path) -> None:
    """``--`` directly behind the script is still consumed; later tokens stay with the script."""
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([str(script), "--", "-o", "result.txt", "--version"])

    assert config.script == script.resolve()
    assert config.script_args == ["-o", "result.txt", "--version"]


def test_parse_args_script_path_equal_to_option_value(tmp_path: Path) -> None:
    """The value of ``--out-dir`` may equal the script path; the second token is the script."""
    script = tmp_path / "same-name"
    _write_script(script)

    config = _parse_args(["--out-dir", str(script), str(script), "--version"])

    assert config.out_dir == script.resolve()
    assert config.script == script.resolve()
    assert config.script_args == ["--version"]


def test_parse_args_unknown_option_before_script_is_still_the_script_token(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An unknown option before the script still occupies the script-path slot."""
    script = tmp_path / "app.py"
    _write_script(script)

    with pytest.raises(SystemExit) as excinfo:
        _parse_args(["--not-a-recorder-flag", str(script)])

    assert excinfo.value.code == 2
    assert "--not-a-recorder-flag" in capsys.readouterr().err


def test_parse_args_clustered_short_flags_before_script_still_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``-Vo`` before the script is still the recorder version flag, as today."""
    script = tmp_path / "app.py"
    _write_script(script)

    with pytest.raises(SystemExit) as version_exit:
        _parse_args(["-Vo", str(script)])
    # argparse binds the script token to ``-o`` and then ``-V`` exits.
    assert version_exit.value.code == 0
    assert "codetracer-python-recorder" in capsys.readouterr().out


def test_parse_args_version_and_help_before_script_still_exit(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    with pytest.raises(SystemExit) as version_exit:
        _parse_args(["--version", str(script)])
    assert version_exit.value.code == 0
    assert "codetracer-python-recorder" in capsys.readouterr().out

    with pytest.raises(SystemExit) as help_exit:
        _parse_args(["--help", str(script)])
    assert help_exit.value.code == 0
    assert "usage:" in capsys.readouterr().out


@pytest.mark.parametrize(
    "argv_for",
    [
        lambda script: ["--log-level", "debug", str(script)],
        lambda script: ["--log-level=debug", str(script)],
        lambda script: ["--log-file", "recorder.log", str(script)],
        lambda script: ["--activation-path", str(script), str(script)],
        lambda script: ["--on-recorder-error", "disable", str(script)],
        lambda script: ["--io-capture", "off", str(script)],
        lambda script: ["--monitoring-tool-id", "3", str(script)],
        lambda script: ["--omniscient-db", "off", str(script)],
    ],
)
def test_parse_args_valued_options_before_script(tmp_path: Path, argv_for) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args(argv_for(script))

    assert config.script == script.resolve()
    assert config.script_args == []


@pytest.mark.parametrize(
    "behind",
    [
        ["--log-level", "debug"],
        ["--log-level=debug"],
        ["--help"],
        ["--version"],
        ["-o", "result.txt"],
    ],
)
def test_parse_args_valued_and_help_options_behind_script(
    tmp_path: Path, behind: list[str]
) -> None:
    script = tmp_path / "app.py"
    _write_script(script)

    config = _parse_args([str(script), *behind])

    assert config.script == script.resolve()
    assert config.script_args == behind


@pytest.mark.parametrize(
    ("code", "expected_status", "expected_stderr"),
    [
        (None, 0, ""),
        (0, 0, ""),
        (3, 3, ""),
        (True, 1, ""),
        (False, 0, ""),
        ("message", 1, "message\n"),
        ((1, 2), 1, "(1, 2)\n"),
    ],
)
def test_system_exit_status_matches_python_sys_exit(
    code: object,
    expected_status: int,
    expected_stderr: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The shared helper follows CPython's ``sys.exit`` documentation."""
    from codetracer_python_recorder.cli import _system_exit_status

    status = _system_exit_status(SystemExit(code))
    captured = capsys.readouterr()

    assert status == expected_status
    assert captured.err == expected_stderr
    assert captured.out == ""


def test_system_exit_status_prints_non_integer_once(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from codetracer_python_recorder.cli import _system_exit_status

    _system_exit_status(SystemExit("message"))
    captured = capsys.readouterr()
    assert captured.err == "message\n"
    assert captured.err.count("message") == 1


def _run_python(script: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        check=False,
    )


def _run_recorder(
    script: Path,
    *,
    extra_args: list[str] | None = None,
    disabled: bool = False,
    out_dir: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.pop(ENV_OUT_DIR, None)
    if disabled:
        env[ENV_DISABLED] = "1"
    else:
        env.pop(ENV_DISABLED, None)
    args = [sys.executable, "-m", "codetracer_python_recorder"]
    if extra_args:
        args.extend(extra_args)
    if out_dir is not None:
        args.extend(["--out-dir", str(out_dir)])
    args.append(str(script))
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _assert_python_stderr_once(python_stderr: str, recorder_stderr: str, *, context: str) -> None:
    """``python script.py`` writes a non-integer ``sys.exit`` payload once."""
    if not python_stderr:
        return
    assert python_stderr in recorder_stderr, (
        f"{context}: expected Python's sys.exit text {python_stderr!r} on "
        f"stderr, got {recorder_stderr!r}"
    )
    assert recorder_stderr.count(python_stderr) == 1, (
        f"{context}: sys.exit text must be printed once, got {recorder_stderr!r}"
    )


@pytest.mark.parametrize(("case", "source"), _SYS_EXIT_SCRIPTS)
def test_disabled_cli_matches_python_sys_exit(case: str, source: str, tmp_path: Path) -> None:
    """With recording disabled the CLI is a stand-in for ``python script.py``."""
    script = tmp_path / f"{case}.py"
    script.write_text(source, encoding="utf-8")

    python = _run_python(script)
    recorder = _run_recorder(script, disabled=True)

    assert recorder.returncode == python.returncode, (
        f"{case}: disabled recorder status {recorder.returncode} != "
        f"python status {python.returncode}; stderr={recorder.stderr!r}"
    )
    _assert_python_stderr_once(python.stderr, recorder.stderr, context=f"{case} disabled")


@pytest.mark.parametrize(("case", "source"), _SYS_EXIT_SCRIPTS)
def test_propagate_cli_matches_python_sys_exit(case: str, source: str, tmp_path: Path) -> None:
    """``--propagate-script-exit`` mirrors ``python script.py`` status and text."""
    script = tmp_path / f"{case}.py"
    script.write_text(source, encoding="utf-8")
    trace_dir = tmp_path / "trace"

    python = _run_python(script)
    recorder = _run_recorder(
        script,
        extra_args=["--propagate-script-exit"],
        out_dir=trace_dir,
    )

    assert recorder.returncode == python.returncode, (
        f"{case}: propagated recorder status {recorder.returncode} != "
        f"python status {python.returncode}; stderr={recorder.stderr!r}"
    )
    _assert_python_stderr_once(python.stderr, recorder.stderr, context=f"{case} propagate")


@pytest.mark.parametrize(("case", "source"), _SYS_EXIT_SCRIPTS)
def test_recorded_cli_sys_exit_matches_python_stderr_and_keeps_policy(
    case: str, source: str, tmp_path: Path
) -> None:
    """Recording still suppresses a failed script's status, matching Python's text.

    A successful ``sys.exit()`` / ``sys.exit(None)`` must not be reported as
    a failure.  ``sys.exit(3)`` keeps today's policy: the process returns 0
    and the downgrade notice names status 3.
    """
    script = tmp_path / f"{case}.py"
    script.write_text(source, encoding="utf-8")
    trace_dir = tmp_path / "trace"

    python = _run_python(script)
    recorder = _run_recorder(script, out_dir=trace_dir)

    # Existing policy: a recorded script that fails still yields 0 unless
    # --propagate-script-exit is given.
    assert recorder.returncode == 0, recorder.stderr
    _assert_python_stderr_once(python.stderr, recorder.stderr, context=f"{case} recorded")
    if python.returncode == 0:
        assert "returning 0" not in recorder.stderr, (
            f"{case}: a successful sys.exit must not be reported as a "
            f"suppressed failure; stderr={recorder.stderr!r}"
        )
    else:
        assert f"status {python.returncode}; returning 0" in recorder.stderr, (
            f"{case}: expected the existing downgrade notice for status "
            f"{python.returncode}; stderr={recorder.stderr!r}"
        )
