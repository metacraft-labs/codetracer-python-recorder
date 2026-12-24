"""Unit tests for session helper functions."""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from codetracer_python_recorder import session


def test_coerce_format_accepts_supported_aliases() -> None:
    assert session._coerce_format("ctfs") == "ctfs"
    assert session._coerce_format("CTFS") == "ctfs"
    assert session._coerce_format("binary") == "binary"


@pytest.mark.parametrize("value", ["json", "JSON"])
def test_coerce_format_rejects_json(value: str) -> None:
    """The production recorder writes no JSON trace.

    JSON traces come only from the pure-Python test oracle, and CodeTracer
    cannot open them.
    """
    with pytest.raises(ValueError) as excinfo:
        session._coerce_format(value)
    assert "unsupported trace format" in str(excinfo.value)


def test_coerce_format_rejects_unknown_value() -> None:
    with pytest.raises(ValueError) as excinfo:
        session._coerce_format("yaml")
    assert "unsupported trace format" in str(excinfo.value)


def _set_home(monkeypatch: pytest.MonkeyPatch, home_dir: Path) -> None:
    """Point ``~`` expansion at *home_dir* on every platform.

    ``os.path.expanduser`` consults ``HOME`` on POSIX but ``USERPROFILE``
    (then ``HOMEDRIVE`` + ``HOMEPATH``) on Windows, so a test that only
    sets ``HOME`` does not actually relocate ``~`` on Windows.  Set all of
    them so the override is honoured regardless of platform.
    """
    home_str = str(home_dir)
    monkeypatch.setenv("HOME", home_str)
    monkeypatch.setenv("USERPROFILE", home_str)
    drive, tail = os.path.splitdrive(home_str)
    monkeypatch.setenv("HOMEDRIVE", drive)
    monkeypatch.setenv("HOMEPATH", tail or os.sep)


def test_validate_trace_path_expands_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    target = home_dir / "traces"

    _set_home(monkeypatch, home_dir)
    path = session._validate_trace_path(Path("~/traces"))

    assert path == target
    assert path.parent == home_dir


def test_validate_trace_path_rejects_file(tmp_path: Path) -> None:
    file_path = tmp_path / "trace.bin"
    file_path.write_text("stub")
    with pytest.raises(ValueError):
        session._validate_trace_path(file_path)


def test_normalize_activation_path_handles_none() -> None:
    assert session._normalize_activation_path(None) is None


def test_normalize_activation_path_expands_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home_dir = tmp_path / "home"
    home_dir.mkdir()
    script = home_dir / "script.py"
    script.write_text("print('hi')\n")

    _set_home(monkeypatch, home_dir)
    result = session._normalize_activation_path("~/script.py")

    assert result == str(script)


@pytest.fixture(autouse=True)
def clear_active_session() -> None:
    session._active_session = None
    yield
    session._active_session = None


def test_trace_session_stop_clears_global(monkeypatch: pytest.MonkeyPatch) -> None:
    called = {"stop_exit_codes": [], "start": False}

    def fake_start(*args, **kwargs) -> None:
        called["start"] = True

    def fake_stop(exit_code: int | None = None) -> None:
        called["stop_exit_codes"].append(exit_code)

    monkeypatch.setattr(session, "_start_backend", fake_start)
    monkeypatch.setattr(session, "_stop_backend", fake_stop)
    monkeypatch.setattr(session, "_is_tracing_backend", lambda: session._active_session is not None)

    session._active_session = session.TraceSession(path=Path("/tmp"), format="ctfs")
    session.stop()
    assert session._active_session is None
    assert called["stop_exit_codes"] == [None]


def test_trace_session_flush_noop_when_inactive(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "_is_tracing_backend", lambda: False)
    flushed = []

    def fake_flush() -> None:
        flushed.append(True)

    monkeypatch.setattr(session, "_flush_backend", fake_flush)
    session.flush()
    assert flushed == []


def test_trace_context_manager_starts_and_stops(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    calls = {"start": [], "stop": []}

    trace_state = {"active": False}

    def fake_start(
        path: str,
        fmt: str,
        activation: str | None,
        filters: list[str] | None,
        test_framework: str | None = None,
    ) -> None:
        trace_state["active"] = True
        calls["start"].append((Path(path), fmt, activation, filters))

    def fake_stop(exit_code: int | None = None) -> None:
        trace_state["active"] = False
        calls["stop"].append(exit_code)

    monkeypatch.setattr(session, "_start_backend", fake_start)
    monkeypatch.setattr(session, "_stop_backend", fake_stop)
    monkeypatch.setattr(session, "_is_tracing_backend", lambda: trace_state["active"])
    monkeypatch.setattr(session, "_flush_backend", lambda: None)

    target = tmp_path / "trace"
    target.mkdir()
    with session.trace(target, format="binary") as handle:
        assert isinstance(handle, session.TraceSession)
        assert handle.path == target.expanduser()
        assert handle.format == "binary"

    assert calls["start"] == [(target, "binary", None, None)]
    assert calls["stop"] == [None]


def test_stop_forwards_exit_code(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[int | None] = []

    monkeypatch.setattr(session, "_is_tracing_backend", lambda: True)
    monkeypatch.setattr(session, "_stop_backend", lambda code=None: captured.append(code))

    session._active_session = session.TraceSession(path=Path("/tmp"), format="ctfs")
    session.stop(exit_code=123)
    assert captured == [123]
    assert session._active_session is None


def test_normalize_trace_filter_handles_none() -> None:
    assert session._normalize_trace_filter(None) is None


def test_normalize_trace_filter_expands_sequence(tmp_path: Path) -> None:
    filters_dir = tmp_path / "filters"
    filters_dir.mkdir()
    default = filters_dir / "default.toml"
    default.write_text("# default\n", encoding="utf-8")
    overrides = filters_dir / "overrides.toml"
    overrides.write_text("# overrides\n", encoding="utf-8")

    result = session._normalize_trace_filter(
        [default, f"{overrides}::{default}", overrides]
    )

    assert result == [
        str(default.resolve()),
        str(overrides.resolve()),
        str(default.resolve()),
        str(overrides.resolve()),
    ]


def test_normalize_trace_filter_rejects_missing_file(tmp_path: Path) -> None:
    missing = tmp_path / "filters" / "absent.toml"
    with pytest.raises(FileNotFoundError):
        session._normalize_trace_filter(str(missing))


@pytest.mark.parametrize("empty", ["", "  ", "::"])
def test_normalize_trace_filter_rejects_empty_entry(tmp_path: Path, empty: str) -> None:
    present = tmp_path / "filter.toml"
    present.write_text("# filter\n", encoding="utf-8")
    with pytest.raises(ValueError):
        session._normalize_trace_filter([str(present), empty])
