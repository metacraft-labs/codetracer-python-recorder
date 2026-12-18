"""Tool-id selection for the recorder's ``sys.monitoring`` registration.

CPython documents tool ids 0 through 5. ``DEBUGGER_ID`` (0) is the
debugger slot; 1, 2 and 5 are the coverage, profiler and optimizer slots.
The remaining ids, 3 and 4, are the unassigned ones a tool may fall back
to. See https://docs.python.org/3/library/sys.monitoring.html#tool-identifiers.

The recorder is a debugger. It claims ``DEBUGGER_ID`` unless the caller
pins another id, and it gives that id back when the session stops.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import codetracer_python_recorder as codetracer
from codetracer_python_recorder.cli import _parse_args

# Ids the monitoring docs leave unassigned (everything in 0..=5 except
# DEBUGGER_ID, COVERAGE_ID, PROFILER_ID and OPTIMIZER_ID).
FREE_TOOL_IDS = (3, 4)
TOOL_NAME = "codetracer"


def _tools_named(name: str) -> list[int]:
    """Return every live tool id registered under ``name``, in order."""
    return [tool_id for tool_id in range(6) if sys.monitoring.get_tool(tool_id) == name]


def _unpin() -> None:
    """Return the policy to automatic selection.

    The base recorder has no tool-id argument yet, so the call raises
    ``TypeError`` there. Later tests in this file still have to run, and
    on that revision there is no pin to clear.
    """
    try:
        codetracer.configure_policy(monitoring_tool_id="auto")
    except TypeError:
        return
    assert codetracer.policy_snapshot()["monitoring_tool_id"] is None


def _hold(tool_id: int, name: str) -> None:
    current = sys.monitoring.get_tool(tool_id)
    assert current is None, (
        f"tool id {tool_id} is already held by {current!r}; this test needs a free slot"
    )
    sys.monitoring.use_tool_id(tool_id, name)


def _release(tool_id: int) -> None:
    if sys.monitoring.get_tool(tool_id) is not None:
        sys.monitoring.free_tool_id(tool_id)


def test_default_tool_id_is_debugger_and_released_on_shutdown(tmp_path: Path) -> None:
    """An unpinned session takes DEBUGGER_ID and frees it on stop."""
    _unpin()
    assert _tools_named(TOOL_NAME) == []

    session = codetracer.start(tmp_path, apply_env_policy=False)
    try:
        assert _tools_named(TOOL_NAME) == [sys.monitoring.DEBUGGER_ID]
    finally:
        session.stop()

    assert _tools_named(TOOL_NAME) == []


def test_explicit_override_pins_the_requested_tool_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Env, ``configure_policy`` and the CLI can each pin a tool id."""
    env_id = FREE_TOOL_IDS[1]
    api_id = sys.monitoring.PROFILER_ID
    cli_id = FREE_TOOL_IDS[0]
    monkeypatch.delenv("CODETRACER_MONITORING_TOOL_ID", raising=False)
    try:
        monkeypatch.setenv("CODETRACER_MONITORING_TOOL_ID", str(env_id))
        session = codetracer.start(tmp_path / "env")
        try:
            assert _tools_named(TOOL_NAME) == [env_id]
            assert codetracer.policy_snapshot()["monitoring_tool_id"] == env_id
        finally:
            session.stop()

        monkeypatch.delenv("CODETRACER_MONITORING_TOOL_ID", raising=False)
        codetracer.configure_policy(monitoring_tool_id=api_id)
        session = codetracer.start(tmp_path / "api", apply_env_policy=False)
        try:
            assert _tools_named(TOOL_NAME) == [api_id]
            assert codetracer.policy_snapshot()["monitoring_tool_id"] == api_id
        finally:
            session.stop()

        script = tmp_path / "entry.py"
        script.write_text("print('tool id')\n", encoding="utf-8")
        config = _parse_args(["--monitoring-tool-id", str(cli_id), str(script)])
        assert config.policy_overrides["monitoring_tool_id"] == cli_id
    finally:
        _unpin()


def test_falls_back_to_the_next_free_id_when_the_debugger_id_is_taken(
    tmp_path: Path,
) -> None:
    """A taken default id yields the next unassigned id, then that id is freed."""
    _unpin()
    _hold(sys.monitoring.DEBUGGER_ID, "other-debugger")
    try:
        session = codetracer.start(tmp_path, apply_env_policy=False)
        try:
            assert _tools_named(TOOL_NAME) == [FREE_TOOL_IDS[0]]
            assert sys.monitoring.get_tool(sys.monitoring.DEBUGGER_ID) == "other-debugger"
            for reserved in (
                sys.monitoring.COVERAGE_ID,
                sys.monitoring.PROFILER_ID,
                sys.monitoring.OPTIMIZER_ID,
            ):
                assert sys.monitoring.get_tool(reserved) != TOOL_NAME
        finally:
            session.stop()
        assert sys.monitoring.get_tool(FREE_TOOL_IDS[0]) is None
        assert sys.monitoring.get_tool(sys.monitoring.DEBUGGER_ID) == "other-debugger"

        # 3 is the first free id and is now taken too, so the next one is 4.
        _hold(FREE_TOOL_IDS[0], "free-slot-a")
        session = codetracer.start(tmp_path / "next", apply_env_policy=False)
        try:
            assert _tools_named(TOOL_NAME) == [FREE_TOOL_IDS[1]]
        finally:
            session.stop()
        assert sys.monitoring.get_tool(FREE_TOOL_IDS[1]) is None
    finally:
        _release(FREE_TOOL_IDS[0])
        _release(sys.monitoring.DEBUGGER_ID)


def test_pinned_tool_id_names_the_tool_that_already_holds_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pin that is already taken fails and names the holder."""
    pinned = FREE_TOOL_IDS[1]
    holder = "resident-tool"
    monkeypatch.setenv("CODETRACER_MONITORING_TOOL_ID", str(pinned))
    _hold(pinned, holder)
    session = None
    try:
        with pytest.raises(codetracer.RecorderError) as excinfo:
            session = codetracer.start(tmp_path)
        message = str(excinfo.value)
        assert holder in message
        assert str(pinned) in message
        assert codetracer.is_tracing() is False
        assert sys.monitoring.get_tool(pinned) == holder
    finally:
        if session is not None:
            session.stop()
        _release(pinned)
        _unpin()


def test_unpinned_search_names_every_conflict_when_no_id_is_free(tmp_path: Path) -> None:
    """With the debugger id and both free ids taken, startup names each holder."""
    _unpin()
    reservations = (
        (sys.monitoring.DEBUGGER_ID, "other-debugger"),
        (FREE_TOOL_IDS[0], "free-slot-a"),
        (FREE_TOOL_IDS[1], "free-slot-b"),
    )
    for tool_id, name in reservations:
        _hold(tool_id, name)
    session = None
    try:
        with pytest.raises(codetracer.RecorderError) as excinfo:
            session = codetracer.start(tmp_path, apply_env_policy=False)
        message = str(excinfo.value)
        for _, name in reservations:
            assert name in message
        assert codetracer.is_tracing() is False
    finally:
        if session is not None:
            session.stop()
        for tool_id, _name in reversed(reservations):
            _release(tool_id)


def test_configure_policy_none_keeps_the_pin_and_auto_clears_it() -> None:
    """``None`` leaves the pin unchanged, like every other policy keyword."""
    try:
        codetracer.configure_policy(monitoring_tool_id=FREE_TOOL_IDS[1])
        codetracer.configure_policy(monitoring_tool_id=None)
        assert codetracer.policy_snapshot()["monitoring_tool_id"] == FREE_TOOL_IDS[1]
        codetracer.configure_policy()
        assert codetracer.policy_snapshot()["monitoring_tool_id"] == FREE_TOOL_IDS[1]

        codetracer.configure_policy(monitoring_tool_id="auto")
        assert codetracer.policy_snapshot()["monitoring_tool_id"] is None

        codetracer.configure_policy(monitoring_tool_id="3")
        assert codetracer.policy_snapshot()["monitoring_tool_id"] == 3
        codetracer.configure_policy(monitoring_tool_id="")
        assert codetracer.policy_snapshot()["monitoring_tool_id"] is None

        with pytest.raises(TypeError):
            codetracer.configure_policy(monitoring_tool_id=True)
        assert codetracer.policy_snapshot()["monitoring_tool_id"] is None
    finally:
        _unpin()


def test_invalid_tool_id_is_rejected(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Values outside the documented 0..=5 range are rejected."""
    with pytest.raises(codetracer.RecorderError) as excinfo:
        codetracer.configure_policy(monitoring_tool_id=99)
    assert "99" in str(excinfo.value)

    script = tmp_path / "entry.py"
    script.write_text("print('tool id')\n", encoding="utf-8")
    with pytest.raises(SystemExit) as exit_info:
        _parse_args(["--monitoring-tool-id", "99", str(script)])
    assert exit_info.value.code == 2
    error_text = capsys.readouterr().err
    assert "99" in error_text
    assert "0" in error_text
    assert "5" in error_text


def test_unexpected_use_tool_id_failure_is_not_reported_as_a_conflict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only ``ValueError`` means "id taken"; other failures propagate as-is.

    Otherwise a broken ``use_tool_id`` would send the search on to the next
    id and end in a misleading "already in use" error.
    """
    _unpin()
    real_use_tool_id = sys.monitoring.use_tool_id
    attempts: list[int] = []

    def broken_use_tool_id(tool_id: int, name: str) -> None:
        attempts.append(tool_id)
        raise RuntimeError("use_tool_id exploded")

    monkeypatch.setattr(sys.monitoring, "use_tool_id", broken_use_tool_id)
    session = None
    try:
        with pytest.raises(RuntimeError, match="use_tool_id exploded") as excinfo:
            session = codetracer.start(tmp_path, apply_env_policy=False)
        assert "ERR_MONITORING_TOOL_ID_IN_USE" not in str(excinfo.value)
        assert attempts == [sys.monitoring.DEBUGGER_ID]
        assert codetracer.is_tracing() is False
    finally:
        monkeypatch.setattr(sys.monitoring, "use_tool_id", real_use_tool_id)
        if session is not None:
            session.stop()
    assert _tools_named(TOOL_NAME) == []
