"""Exit-payload coverage for the recorder.

The recorder records the process / session exit status as the
*top-level* return value of the recorded trace: ``sys.exit(N)`` unwinds
the synthetic ``<__main__>`` frame carrying the ``SystemExit`` object,
and a session stopped without a script exit code records the ``<exit>``
placeholder.  These tests pin that behaviour.

Per ``codetracer-specs/Recorder-CLI-Conventions.md`` §4 the recorder is
CTFS-only: it emits a single ``<program>.ct`` container and never the
legacy ``trace.json`` / ``trace_metadata.json`` sidecars (retired in
commit ``efcfe28``, "#254 Phase 2").  The pre-CTFS version of this file
read the exit value from the ``trace.json`` event stream and the
``process_exit_status`` field of the ``trace_metadata.json`` sidecar.
Both sidecars are gone; the exit value is now decoded from the ``.ct``
container's call stream via ``ct-print --full`` — the canonical CTFS
reader from ``codetracer-trace-format-nim``, exactly as
``test_cli_integration.py`` does.  The asserted fact — that the
recorder records the exact exit code / placeholder as the top-level
return — is unchanged in strength: a recorder that drops or corrupts
the exit payload still fails the test loudly.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from .support.ctfs import ct_print_full, find_ct_file


REPO_ROOT = Path(__file__).resolve().parents[2]


def _all_return_values(trace_dir: Path) -> list[dict[str, object]]:
    """Return every decoded ``call_exit.return_value`` in event order.

    ``ct-print --full`` materialises each recorded frame return as a
    ``call_exit`` event carrying the decoded ValueRecord.  Raises an
    ``AssertionError`` (rather than returning an empty list) when the
    trace has no returns at all, so a recorder that records nothing
    fails loudly.
    """
    bundle = ct_print_full(find_ct_file(trace_dir))
    returns = [
        event["return_value"] for event in bundle["events"] if event.get("kind") == "call_exit"
    ]
    assert returns, (
        "trace did not contain any call_exit return values; "
        f"event kinds: {[e.get('kind') for e in bundle['events']]}"
    )
    return returns


def _toplevel_exit_code_text(trace_dir: Path) -> str:
    """Return the exit code recorded by a CLI ``sys.exit(N)`` run.

    A CLI script run has a single synthetic depth-0 ``<__main__>``
    frame.  ``sys.exit(N)`` unwinds it carrying the ``SystemExit``
    object, which ``ct-print --full`` decodes as the frame's
    ``return_value`` — a ``Raw`` ValueRecord whose ``r`` payload is
    ``str(N)``.  Raises an ``AssertionError`` when no such frame is
    present so a dropped/renamed top-level frame fails loudly.
    """
    bundle = ct_print_full(find_ct_file(trace_dir))
    toplevel_exits = [
        event
        for event in bundle["events"]
        if event.get("kind") == "call_exit" and event.get("depth") == 0
    ]
    assert toplevel_exits, (
        "trace did not contain a depth-0 call_exit for the <__main__> frame; "
        f"events: {[e.get('kind') for e in bundle['events']]}"
    )
    assert len(toplevel_exits) == 1, (
        "expected exactly one depth-0 frame for a CLI script run, got "
        f"{[e.get('function') for e in toplevel_exits]}"
    )
    value = toplevel_exits[0]["return_value"]
    kind = value.get("kind")
    # ``sys.exit(N)`` unwinds the frame with the SystemExit object,
    # decoded as Raw; an integer-typed return would also be acceptable.
    if kind == "Raw":
        return str(value.get("r"))
    if kind == "Int":
        return str(value.get("i"))
    raise AssertionError(f"top-level exit return must encode the exit code, got {value!r}")


def test_cli_records_exit_code_in_toplevel_return(tmp_path: Path) -> None:
    script = tmp_path / "exit_script.py"
    script.write_text(
        "import sys\nsys.exit(3)\n",
        encoding="utf-8",
    )

    trace_dir = tmp_path / "trace"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "codetracer_python_recorder",
            "--out-dir",
            str(trace_dir),
            str(script),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    # Default policy: the recorder does not propagate the script exit
    # code, so the process itself exits 0 but logs the observed status.
    assert result.returncode == 0, result.stderr
    assert "status 3; returning 0" in result.stderr

    # The recorder must record exit code 3 as the top-level return value:
    # ``sys.exit(3)`` unwinds ``<__main__>`` carrying ``SystemExit(3)``.
    assert _toplevel_exit_code_text(trace_dir) == "3", (
        "expected exit code 3 in the top-level return"
    )


def test_cli_can_propagate_script_exit(tmp_path: Path) -> None:
    script = tmp_path / "exit_script.py"
    script.write_text(
        "import sys\nsys.exit(5)\n",
        encoding="utf-8",
    )

    trace_dir = tmp_path / "trace"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "codetracer_python_recorder",
            "--out-dir",
            str(trace_dir),
            "--propagate-script-exit",
            str(script),
        ],
        capture_output=True,
        text=True,
        check=False,
    )

    # With --propagate-script-exit the recorder mirrors the script's exit
    # code and does NOT print the "returning 0" downgrade notice.
    assert result.returncode == 5, result.stderr
    assert "status 5; returning 0" not in result.stderr

    # The recorder must still record exit code 5 as the top-level return.
    assert _toplevel_exit_code_text(trace_dir) == "5", (
        "expected exit code 5 in the top-level return"
    )


def test_default_exit_payload_uses_placeholder(tmp_path: Path) -> None:
    trace_dir = tmp_path / "trace"
    trace_dir.mkdir()

    # Directly call the start/stop API without providing an exit code.
    # A session stopped this way records the ``<exit>`` placeholder as the
    # top-level return value rather than a concrete integer.
    script = (
        "import json\n"
        "from pathlib import Path\n"
        "import codetracer_python_recorder as codetracer\n"
        f"trace_dir = Path({json.dumps(str(trace_dir))!s})\n"
        "session = codetracer.start(trace_dir)\n"
        "session.stop()\n"
    )
    subprocess.run([sys.executable, "-c", script], check=True)

    # ``emit_session_exit`` registers exactly one session-exit return; for
    # a session stopped without an exit code it is the ``<exit>`` String
    # placeholder.  It must be present and must be that exact sentinel.
    returns = _all_return_values(trace_dir)
    placeholders = [
        value
        for value in returns
        if value.get("kind") == "String" and value.get("text") == "<exit>"
    ]
    assert len(placeholders) == 1, (
        "expected exactly one '<exit>' String placeholder among the recorded "
        f"return values, got {returns!r}"
    )


# Payloads whose status and stderr ``python script.py`` defines.  The
# recorder must agree with that definition: None / no argument succeed,
# an integer is the status, and any other object is printed once.
# https://docs.python.org/3/library/sys.html#sys.exit
_SYS_EXIT_SCRIPTS: tuple[tuple[str, str], ...] = (
    ("no_argument", "import sys\nsys.exit()\n"),
    ("none", "import sys\nsys.exit(None)\n"),
    ("zero", "import sys\nsys.exit(0)\n"),
    ("three", "import sys\nsys.exit(3)\n"),
    ("string", "import sys\nsys.exit('message')\n"),
    ("tuple", "import sys\nsys.exit((1, 2))\n"),
)


def _run_python(script: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        check=False,
    )


def _recorder_env(*, disabled: bool = False) -> dict[str, str]:
    env = os.environ.copy()
    env.pop("CODETRACER_PYTHON_RECORDER_OUT_DIR", None)
    if disabled:
        env["CODETRACER_PYTHON_RECORDER_DISABLED"] = "1"
    else:
        env.pop("CODETRACER_PYTHON_RECORDER_DISABLED", None)
    return env


def _run_recorder(
    script: Path,
    *,
    extra_args: list[str] | None = None,
    disabled: bool = False,
    out_dir: Path | None = None,
) -> subprocess.CompletedProcess[str]:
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
        env=_recorder_env(disabled=disabled),
    )


def _assert_python_stderr_once(python_stderr: str, recorder_stderr: str, *, context: str) -> None:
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
def test_cli_sys_exit_matches_python_when_recording(case: str, source: str, tmp_path: Path) -> None:
    """Recorded ``sys.exit`` payloads follow CPython, without changing policy.

    Default policy still returns 0 when the script fails.  The status
    passed to the recording, the downgrade notice, and any non-integer
    ``sys.exit`` text must match what ``python script.py`` would do.
    """
    script = tmp_path / f"{case}.py"
    script.write_text(source, encoding="utf-8")
    trace_dir = tmp_path / "trace"

    python = _run_python(script)
    recorder = _run_recorder(script, out_dir=trace_dir)

    assert recorder.returncode == 0, recorder.stderr
    _assert_python_stderr_once(python.stderr, recorder.stderr, context=f"{case} recorded")
    if python.returncode == 0:
        assert "returning 0" not in recorder.stderr, recorder.stderr
    else:
        assert f"status {python.returncode}; returning 0" in recorder.stderr

    assert _toplevel_exit_code_text(trace_dir) == str(python.returncode), (
        f"{case}: recording must store Python's exit status {python.returncode}"
    )


@pytest.mark.parametrize(("case", "source"), _SYS_EXIT_SCRIPTS)
def test_cli_sys_exit_matches_python_when_propagating(
    case: str, source: str, tmp_path: Path
) -> None:
    """``--propagate-script-exit`` returns the same status as ``python script.py``."""
    script = tmp_path / f"{case}.py"
    script.write_text(source, encoding="utf-8")
    trace_dir = tmp_path / "trace"

    python = _run_python(script)
    recorder = _run_recorder(
        script,
        extra_args=["--propagate-script-exit"],
        out_dir=trace_dir,
    )

    assert recorder.returncode == python.returncode, recorder.stderr
    _assert_python_stderr_once(python.stderr, recorder.stderr, context=f"{case} propagate")
    if python.returncode != 0:
        assert "returning 0" not in recorder.stderr
    assert _toplevel_exit_code_text(trace_dir) == str(python.returncode)


@pytest.mark.parametrize(("case", "source"), _SYS_EXIT_SCRIPTS)
def test_cli_sys_exit_matches_python_when_recording_disabled(
    case: str, source: str, tmp_path: Path
) -> None:
    """``CODETRACER_PYTHON_RECORDER_DISABLED`` must exit like ``python script.py``."""
    script = tmp_path / f"{case}.py"
    script.write_text(source, encoding="utf-8")

    python = _run_python(script)
    recorder = _run_recorder(script, disabled=True)

    assert recorder.returncode == python.returncode, recorder.stderr
    _assert_python_stderr_once(python.stderr, recorder.stderr, context=f"{case} disabled")
