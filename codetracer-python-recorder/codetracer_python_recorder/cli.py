"""Command-line interface for the Codetracer Python recorder.

The CLI is CTFS-only per ``codetracer-specs/Recorder-CLI-Conventions.md``
§4: there is no ``--format`` flag and no ``CODETRACER_FORMAT`` environment
variable. Use ``ct print`` (shipped with ``codetracer-trace-format-nim``)
to convert recorded CTFS traces to JSON or other human-readable forms.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import runpy
import sys
import traceback
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Iterable, Sequence

from . import flush, is_tracing, policy_snapshot, start, stop
from .auto_start import ENV_TRACE_FILTER
from .exec_guard import ExecGuard, warn_ended_early
from .formats import DEFAULT_FORMAT
from .session import record_uncaught_exception


# Per ``Recorder-CLI-Conventions.md`` §5, every recorder reads
# ``CODETRACER_<LANG>_RECORDER_OUT_DIR`` as a fallback for ``--out-dir``
# and ``CODETRACER_<LANG>_RECORDER_DISABLED`` to skip recording entirely.
# These complement (and do not replace) the ``CODETRACER_TRACE``
# auto-start path env var defined in ``auto_start.py``.
ENV_OUT_DIR = "CODETRACER_PYTHON_RECORDER_OUT_DIR"
ENV_DISABLED = "CODETRACER_PYTHON_RECORDER_DISABLED"


@dataclass(frozen=True)
class RecorderCLIConfig:
    """Resolved CLI options for a recorder invocation."""

    out_dir: Path
    activation_path: Path | None
    script: Path | None
    script_args: list[str]
    trace_filter: tuple[str, ...]
    policy_overrides: dict[str, object]
    # Test framework support
    pytest_args: list[str] | None
    unittest_args: list[str] | None
    no_framework_filters: bool
    # P6.2: recorder-side autoformat of minified sources (default on;
    # ``--no-autoformat`` opts out).  Threaded into the session config
    # once the record-cmd hook lands in the runtime tracer.
    autoformat: bool = True

    @property
    def format(self) -> str:
        """The trace format is hard-pinned to CTFS — see module docstring."""
        return DEFAULT_FORMAT


def _default_trace_dir() -> Path:
    return Path.cwd() / "trace-out"


def resolve_out_dir(cli_value: Path | None) -> Path:
    """Resolve the output directory using CLI flag → env var → default.

    Per ``Recorder-CLI-Conventions.md`` §5, CLI flags always take
    precedence over environment variables. The fallback chain is:

      1. ``cli_value`` (the value of ``--out-dir`` / ``-o``).
      2. ``CODETRACER_PYTHON_RECORDER_OUT_DIR`` from the environment.
      3. ``./trace-out`` relative to the current working directory.
    """
    if cli_value is not None:
        return Path(cli_value).expanduser().resolve()

    env_value = os.getenv(ENV_OUT_DIR)
    if env_value:
        return Path(env_value).expanduser().resolve()

    return _default_trace_dir().resolve()


def recording_disabled() -> bool:
    """Return ``True`` when ``CODETRACER_PYTHON_RECORDER_DISABLED`` is set.

    Accepts ``1`` and ``true`` (case-insensitive) as truthy values.  Any
    other value (including unset) means recording is enabled.
    """
    raw = os.getenv(ENV_DISABLED)
    if raw is None:
        return False
    return raw.strip().lower() in ("1", "true")


def _help_epilog() -> str:
    """Help text appended to ``--help`` output.

    Documents the env-var fallbacks (per convention §5) and points users
    at ``ct print`` for human-readable conversion (per convention §4).

    The text deliberately avoids the literal strings ``--format`` and
    ``CODETRACER_FORMAT`` so the convention verifier (which checks for
    their absence in ``--help``) keeps passing.  Users who go looking
    for ``--format`` in the help will be redirected by the explicit
    parser.error in ``_parse_args`` if they actually try the flag.
    """
    return (
        "Output format:\n"
        "  The recorder always writes the canonical CTFS trace format. There is no\n"
        "  format-selector flag or environment variable. To convert a recorded CTFS\n"
        "  trace to JSON or text for inspection or golden snapshot fixtures, run\n"
        "  `ct print` (shipped with codetracer-trace-format-nim) on the produced\n"
        "  trace.\n"
        "\n"
        "Environment variables:\n"
        f"  {ENV_OUT_DIR}    Default output directory (overridden by --out-dir).\n"
        f"  {ENV_DISABLED}    Set to 1 or true to skip recording entirely.\n"
        "  CODETRACER_TRACE_FILTER       Trace filter chain for env auto-start.\n"
        "  CODETRACER_TRACE              Auto-start trace path (when imported as a library).\n"
    )


_TRACE_FILTER_COLON = "--trace-filter:"

_FORMAT_REMOVED_MESSAGE = (
    "the --format flag has been removed: the recorder always writes CTFS. "
    "Use `ct print` to convert the trace to JSON or text."
)


def _is_removed_format_flag(arg: str) -> bool:
    """Return ``True`` for the retired ``--format`` and ``--format=VALUE`` spellings."""
    return arg == "--format" or arg.startswith("--format=")


def _recorder_side_unknown_args(known: argparse.Namespace, remainder: Sequence[str]) -> list[str]:
    """Return unknown arguments that stand where recorder options go.

    ``parse_known_args`` has already consumed every recognised recorder
    option together with its value, so a value such as ``--format`` never
    appears here.  ``--pytest`` and ``--unittest`` take
    ``nargs=REMAINDER``, therefore any leftover unknown argument stood
    *before* that flag.  In script mode the same remainder is what the
    parser later splits into an optional ``--``, the script path, and the
    program arguments: a leading ``--`` starts the program, otherwise
    option-like tokens before the first non-option token are still on the
    recorder side of the border.
    """
    if known.pytest is not None or known.unittest is not None:
        return list(remainder)

    pending = list(remainder)
    if pending and pending[0] == "--":
        # Script-mode parsing pops this separator and treats the next
        # token as the script, so nothing in *remainder* is recorder-side.
        return []

    recorder_side: list[str] = []
    for arg in pending:
        # The script path is the first remainder token that is not an
        # unknown option.  ``-`` alone is a non-option in argparse.
        if arg == "--" or arg == "-" or not arg.startswith("-"):
            break
        recorder_side.append(arg)
    return recorder_side


def _following_value_count(action: argparse.Action) -> int | None:
    """How many later tokens *action* consumes, taken from the parser action.

    ``None`` means ``nargs=REMAINDER``: the option owns the rest of the
    command line.  ``0`` is a flag.  argparse uses ``nargs=None`` for the
    default single value of a store or append option.
    """
    nargs = action.nargs
    if nargs == argparse.REMAINDER:
        return None
    if nargs is None:
        return 1
    if nargs == 0:
        return 0
    if isinstance(nargs, int):
        return nargs
    # This CLI does not register optional or variadic recorder options.
    # Treat any other documented nargs as consuming one following token so a
    # future flag cannot silently swallow the script path.
    return 1


def _option_actions_by_string(
    parser: argparse.ArgumentParser,
) -> dict[str, argparse.Action]:
    """Map every registered option spelling to its argparse action."""
    mapping: dict[str, argparse.Action] = {}
    for action in parser._actions:
        for option_string in action.option_strings:
            mapping[option_string] = action
    return mapping


def _match_recorder_option(
    option_map: dict[str, argparse.Action], token: str
) -> tuple[argparse.Action, bool] | None:
    """Return the recorder action for *token* and whether its value is attached.

    Spellings come from the parser: exact names, ``--long=value``,
    ``-oVALUE``, and clusters of short flags such as ``-Vo``.  ``None``
    means *token* is not a recorder option.
    """
    if token in option_map:
        return option_map[token], False
    if token.startswith("--") and "=" in token:
        action = option_map.get(token.split("=", 1)[0])
        if action is not None:
            return action, True
        return None
    if len(token) > 2 and token.startswith("-") and not token.startswith("--"):
        return _match_short_cluster(option_map, token)
    return None


def _match_short_cluster(
    option_map: dict[str, argparse.Action], token: str
) -> tuple[argparse.Action, bool] | None:
    """Match ``-oVALUE`` and clustered short flags such as ``-Vo``.

    The returned flag is true when the value is already inside *token*.
    When a cluster ends on a value-taking short option, the value is the
    next argv token, matching argparse (``-Vo app.py`` binds ``app.py``
    to ``-o``).
    """
    first = option_map.get(token[:2])
    if first is None:
        return None
    index = 1
    last = first
    attached = False
    while index < len(token):
        action = option_map.get(f"-{token[index]}")
        if action is None:
            return first, attached
        last = action
        needed = _following_value_count(action)
        if needed in (0, None):
            index += 1
            attached = False
            continue
        attached = index + 1 < len(token)
        break
    if _following_value_count(last) in (0, None):
        return last, False
    return last, attached


def _token_can_be_option_value(token: str) -> bool:
    """True when argparse would accept *token* as an option's value.

    argparse classifies ``--`` and option-like tokens as non-values, so
    ``--out-dir -- app.py`` still fails with "expected one argument".
    Negative numbers and a lone ``-`` remain values.
    """
    if token == "-" or token == "--":
        return token == "-"
    if not token.startswith("-"):
        return True
    body = token[1:]
    if body[:1].isdigit():
        # ``-3`` / ``-3.0`` are positionals unless a parser registers such
        # an option; this CLI does not.
        digits = body.replace(".", "", 1)
        return digits.isdigit()
    return False


def _split_argv_at_script(
    parser: argparse.ArgumentParser, argv: Sequence[str]
) -> tuple[list[str], list[str] | None]:
    """Split *argv* into recorder options and the program tail.

    Recorder options end at the first token that is not a recorder option
    and not the value of one: the script path, an unknown option, or
    ``--``.  Everything from that token onward is returned unchanged.

    A ``nargs=REMAINDER`` option (``--pytest`` / ``--unittest``) seen on
    the recorder side keeps today's rule: the whole command line is parsed
    together, and the second return value is ``None``.

    Option identity and how many values each option takes are read from
    the parser actions, not from a second hand-written option list.
    """
    option_map = _option_actions_by_string(parser)
    args = list(argv)
    recorder: list[str] = []
    index = 0
    while index < len(args):
        token = args[index]
        if token == "--":
            return recorder, args[index:]
        # ``--trace-filter:PATH`` is rewritten later; argparse itself
        # reports it as unknown, so it is recognised here by the same
        # prefix ``_parse_recorder_options`` already accepts.
        if token.startswith(_TRACE_FILTER_COLON):
            recorder.append(token)
            index += 1
            continue
        matched = _match_recorder_option(option_map, token)
        if matched is None:
            return recorder, args[index:]
        action, attached_value = matched
        needed = _following_value_count(action)
        if needed is None:
            return args, None
        recorder.append(token)
        index += 1
        if attached_value or needed == 0:
            continue
        consumed = 0
        while consumed < needed and index < len(args):
            nxt = args[index]
            if not _token_can_be_option_value(nxt):
                break
            recorder.append(nxt)
            index += 1
            consumed += 1
        if consumed < needed:
            # Leave the incomplete option for argparse to reject, matching
            # ``--out-dir`` with no usable value today.
            return recorder, args[index:]
    return recorder, []


def _parse_recorder_options(
    parser: argparse.ArgumentParser, argv: Sequence[str]
) -> tuple[argparse.Namespace, list[str]]:
    """Parse *argv*, accepting ``--trace-filter:PATH`` for ``--trace-filter=PATH``.

    argparse only knows the ``=`` spelling and returns the ``:`` one as an
    unknown argument. When such an argument is the first unknown one, it stands
    where recorder options go: before the script, ``--pytest`` or
    ``--unittest``. It is rewritten in place and *argv* is parsed again, so
    filters keep their left-to-right order. The same text further on belongs to
    the script or the test framework and is left alone.
    """
    args = list(argv)
    known, remainder = parser.parse_known_args(args)
    while remainder and remainder[0].startswith(_TRACE_FILTER_COLON):
        index = args.index(remainder[0])
        args[index] = "--trace-filter=" + args[index].removeprefix(_TRACE_FILTER_COLON)
        known, remainder = parser.parse_known_args(args)
    return known, remainder


def _parse_args(argv: Sequence[str]) -> RecorderCLIConfig:
    parser = argparse.ArgumentParser(
        prog="codetracer-python-recorder",
        description=(
            "Record a CTFS trace for a Python script using the Codetracer runtime tracer. "
            "All script arguments must be provided after the script path or a '--' separator. "
            "Use `ct print` to convert the recorded trace to JSON or text."
        ),
        epilog=_help_epilog(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument(
        "--version",
        "-V",
        action="version",
        version=f"codetracer-python-recorder {_resolve_package_version() or 'dev'}",
    )
    parser.add_argument(
        "--out-dir",
        "-o",
        type=Path,
        default=None,
        help=(
            "Directory where CTFS trace artefacts will be written "
            "(defaults to ./trace-out, or the value of "
            f"{ENV_OUT_DIR} when set)."
        ),
    )
    parser.add_argument(
        "--activation-path",
        type=Path,
        help=(
            "Optional path used to gate tracing. When provided, tracing begins once the "
            "interpreter enters this file. Defaults to the target script."
        ),
    )
    parser.add_argument(
        "--trace-filter",
        action="append",
        help=(
            "Path to a trace filter file, also accepted as --trace-filter:PATH. "
            "Provide multiple times to chain filters; "
            "specify multiple paths within a single argument using '::' separators. "
            "Filters load after any project default '.codetracer/trace-filter.toml' so "
            "later entries override earlier ones; the CODETRACER_TRACE_FILTER "
            "environment variable accepts the same syntax for env auto-start."
        ),
    )
    parser.add_argument(
        "--on-recorder-error",
        choices=["abort", "disable"],
        help=(
            "How the recorder reacts to internal errors. "
            "'abort' propagates the failure, 'disable' stops tracing but keeps the script running."
        ),
    )
    parser.add_argument(
        "--require-trace",
        action="store_true",
        help="Exit with status 1 if no trace artefacts are produced.",
    )
    parser.add_argument(
        "--keep-partial-trace",
        action="store_true",
        help="Preserve partially written trace artefacts when failures occur.",
    )
    parser.add_argument(
        "--log-level",
        help="Override the recorder log verbosity (examples: info, debug).",
    )
    parser.add_argument(
        "--log-file",
        type=Path,
        help="Write recorder logs to the specified file instead of stderr.",
    )
    parser.add_argument(
        "--json-errors",
        action="store_true",
        help="Emit JSON error trailers on stderr.",
    )
    parser.add_argument(
        "--io-capture",
        choices=["off", "proxies", "proxies+fd"],
        help=(
            "Control stdout/stderr capture. Without this flag, line-aware proxies stay enabled. "
            "'off' disables capture, 'proxies' forces proxies without FD mirroring, "
            "'proxies+fd' also mirrors raw file-descriptor writes."
        ),
    )
    parser.add_argument(
        "--module-name-from-globals",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Derive module names from the Python frame's __name__ attribute (default: enabled). "
            "Use '--no-module-name-from-globals' to fall back to the legacy resolver."
        ),
    )
    parser.add_argument(
        "--propagate-script-exit",
        action=argparse.BooleanOptionalAction,
        default=None,
        help=(
            "Mirror the traced script's exit status when the recorder succeeds (default: disabled). "
            "Use '--no-propagate-script-exit' to force a zero exit status."
        ),
    )
    parser.add_argument(
        "--monitoring-tool-id",
        type=int,
        default=None,
        help=(
            "Pin the sys.monitoring tool id (an integer from 0 to 5). "
            "Without this flag the recorder uses DEBUGGER_ID (0) and, when that "
            "id is already taken, the next free id among 3 and 4. An explicit id "
            "is not replaced when another tool holds it. "
            "CODETRACER_MONITORING_TOOL_ID accepts the same integer, or 'auto' "
            "to clear a pin."
        ),
    )
    # P6.2 (Column-Aware-Tracing-And-Deminification milestone):
    # recorder-side autoformat of minified Python sources via ``black``.
    # Defaults to ``True`` so the recorder matches the JS recorder's
    # default-on behaviour for minified-bundle pre-formatting; users
    # who don't want the formatted sibling materialised can disable
    # via ``--no-autoformat`` or by setting ``CT_AUTOFORMAT=0`` (the
    # env var the replay-server's lazy P4 fallback also reads).
    # See ``src/runtime/autoformat.rs`` for the heuristic + ``black``
    # invocation details; flag is surfaced here so it threads through
    # the recorder session config once the record-cmd hook lands.
    parser.add_argument(
        "--autoformat",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Pre-format minified Python sources at record time via 'black' "
            "(default: on). Use '--no-autoformat' to record minified sources "
            "unformatted; the replay-server's P4 fallback can still format at "
            "view time on machines that have 'black'. Also disabled when "
            "CT_AUTOFORMAT is set to 0/off/false/no."
        ),
    )
    # P0.2 (Performance + E2E Coverage): client-controlled omniscient-DB
    # upload mode. The flag is forwarded to the Monolith's finalize body
    # as the camelCase ``omniscientDbMode`` field per CS-M7. The Python
    # recorder doesn't drive the finalize HTTP itself (the managed-upload
    # path delegates to the Rust ``codetracer_ctfs`` crate); the flag is
    # surfaced here so the CLI accepts the spec-conformant argument and
    # ``codetracer_python_recorder`` can forward it to the upload layer
    # via the ``CODETRACER_OMNISCIENT_DB_MODE`` environment variable. The
    # actual HTTP wire-up lands at the upload site once the
    # ``managed_upload_materialized_trace`` PyO3 binding accepts a mode
    # parameter (deferred; the env-var path keeps the CLI honest today).
    parser.add_argument(
        "--omniscient-db",
        choices=["off", "on", "lazy", "pre-prepared"],
        default=None,
        help=(
            "Omniscient-DB upload mode forwarded to the Monolith as the camelCase "
            "'omniscientDbMode' finalize-body field (CS-M7). 'off' is the default; "
            "'on' eagerly builds the omniscient namespaces server-side; 'lazy' "
            "defers the build until the first omniscient query; 'pre-prepared' "
            "uploads the namespaces inline."
        ),
    )

    # Test framework support - mutually exclusive with script mode
    framework_group = parser.add_mutually_exclusive_group()
    framework_group.add_argument(
        "--pytest",
        nargs=argparse.REMAINDER,
        metavar="ARGS",
        help=(
            "Run pytest with the specified arguments. Everything after --pytest is "
            "passed directly to pytest. Automatically applies pytest-specific filters. "
            "Example: --pytest tests/test_foo.py::test_bar -v"
        ),
    )
    framework_group.add_argument(
        "--unittest",
        nargs=argparse.REMAINDER,
        metavar="ARGS",
        help=(
            "Run unittest with the specified arguments. Everything after --unittest is "
            "passed directly to unittest. Automatically applies unittest-specific filters. "
            "Example: --unittest discover -s tests"
        ),
    )
    parser.add_argument(
        "--no-framework-filters",
        action="store_true",
        help=(
            "Disable automatic framework-specific filters when using --pytest or --unittest. "
            "Only explicit --trace-filter arguments and project defaults will be applied."
        ),
    )

    # Recorder options occupy only the prefix before the script path.
    # ``parse_known_args`` would otherwise claim a later ``-o`` or
    # ``--version`` as a recorder flag.  ``--pytest`` / ``--unittest``
    # still parse the whole line, because those flags own the remainder.
    recorder_argv, program_argv = _split_argv_at_script(parser, argv)
    if program_argv is None:
        known, remainder = _parse_recorder_options(parser, argv)
    else:
        known, remainder = _parse_recorder_options(parser, recorder_argv)
        remainder = [*remainder, *program_argv]

    # Per Recorder-CLI-Conventions.md §4, the recorder is CTFS-only.  We
    # explicitly reject a leftover ``--format`` flag (which used to be
    # accepted in pre-2026-05 versions) so callers see a clear failure
    # rather than silently writing CTFS while believing they asked for
    # JSON.  Only a ``--format`` on the recorder side of the border is
    # rejected: ``parse_known_args`` already separated recorder options
    # from the program, and arguments after the script path, ``--``,
    # ``--pytest`` or ``--unittest`` belong to the program.
    if any(_is_removed_format_flag(arg) for arg in _recorder_side_unknown_args(known, remainder)):
        parser.error(_FORMAT_REMOVED_MESSAGE)

    # Determine execution mode: pytest, unittest, or script
    pytest_args: list[str] | None = None
    unittest_args: list[str] | None = None
    script_path: Path | None = None
    script_args: list[str] = []

    # Everything after --pytest/--unittest is in ``known``, so what is left
    # over stood before it, where only recorder options belong.
    if remainder and (known.pytest is not None or known.unittest is not None):
        framework = "--pytest" if known.pytest is not None else "--unittest"
        parser.error(f"unrecognized arguments before {framework}: {' '.join(remainder)}")

    if known.pytest is not None:
        # Pytest mode - all args after --pytest go to pytest
        pytest_args = known.pytest
        if not pytest_args:
            parser.error("--pytest requires at least one argument (test path or options)")
    elif known.unittest is not None:
        # Unittest mode - all args after --unittest go to unittest
        unittest_args = known.unittest
        if not unittest_args:
            parser.error("--unittest requires at least one argument")
    else:
        # Script mode - parse remaining args as script + script_args
        pending: list[str] = list(remainder)
        if not pending:
            parser.error(
                "missing script to execute (or use --pytest/--unittest for test frameworks)"
            )

        if pending[0] == "--":
            pending.pop(0)
            if not pending:
                parser.error("missing script path after '--'")

        script_token = pending[0]
        script_path = Path(script_token).expanduser()
        if not script_path.exists():
            parser.error(f"script '{script_path}' does not exist")
        script_path = script_path.resolve()

        script_args = pending[1:]
        if script_args and script_args[0] == "--":
            script_args = script_args[1:]

    trace_dir = resolve_out_dir(known.out_dir)

    activation_path: Path | None = None
    if known.activation_path:
        activation_path = Path(known.activation_path).expanduser().resolve()
    elif script_path:
        activation_path = script_path

    policy: dict[str, object] = {}
    if known.on_recorder_error:
        policy["on_recorder_error"] = known.on_recorder_error
    if known.require_trace:
        policy["require_trace"] = True
    if known.keep_partial_trace:
        policy["keep_partial_trace"] = True
    if known.log_level:
        policy["log_level"] = known.log_level
    if known.log_file is not None:
        policy["log_file"] = Path(known.log_file).expanduser().resolve()
    if known.json_errors:
        policy["json_errors"] = True
    if known.io_capture:
        match known.io_capture:
            case "off":
                policy["io_capture_line_proxies"] = False
                policy["io_capture_fd_fallback"] = False
            case "proxies":
                policy["io_capture_line_proxies"] = True
                policy["io_capture_fd_fallback"] = False
            case "proxies+fd":
                policy["io_capture_line_proxies"] = True
                policy["io_capture_fd_fallback"] = True
            case other:  # pragma: no cover - argparse choices block this
                parser.error(f"unsupported io-capture mode '{other}'")
    if known.module_name_from_globals is not None:
        policy["module_name_from_globals"] = known.module_name_from_globals
    if known.propagate_script_exit is not None:
        policy["propagate_script_exit"] = known.propagate_script_exit
    if known.monitoring_tool_id is not None:
        if not 0 <= known.monitoring_tool_id <= 5:
            parser.error(
                f"invalid --monitoring-tool-id {known.monitoring_tool_id} "
                "(expected an integer from 0 to 5)"
            )
        policy["monitoring_tool_id"] = known.monitoring_tool_id

    # P0.2 (Performance + E2E Coverage): set the env-var bridge so the
    # managed-upload session (codetracer_python_recorder.session) and
    # downstream Rust upload layer can forward the omniscient-DB mode
    # to the Monolith's CS-M7 finalize body. Doing this here keeps the
    # CLI spec-conformant ahead of the PyO3 binding accepting a mode
    # parameter directly.
    if known.omniscient_db is not None:
        os.environ["CODETRACER_OMNISCIENT_DB_MODE"] = known.omniscient_db

    # P6.2: ``--no-autoformat`` overrides the default-on behaviour at
    # the CLI level.  Even when the flag says "on", the recorder still
    # respects ``CT_AUTOFORMAT=0/off/false/no`` at the runtime level
    # via ``autoformat_enabled_by_env`` so deployment environments can
    # disable globally without touching every recorder invocation.
    autoformat_flag = bool(known.autoformat) if known.autoformat is not None else True

    return RecorderCLIConfig(
        out_dir=trace_dir,
        activation_path=activation_path,
        script=script_path,
        script_args=script_args,
        trace_filter=tuple(known.trace_filter or ()),
        policy_overrides=policy,
        pytest_args=pytest_args,
        unittest_args=unittest_args,
        no_framework_filters=known.no_framework_filters,
        autoformat=autoformat_flag,
    )


def _resolve_package_version() -> str | None:
    try:
        return metadata.version("codetracer-python-recorder")
    except metadata.PackageNotFoundError:  # pragma: no cover - dev checkout
        return None


def _serialise_metadata(
    trace_dir: Path,
    *,
    script: Path | None = None,
    test_framework: str | None = None,
) -> None:
    """Augment trace metadata with recorder-specific information."""
    metadata_path = trace_dir / "trace_metadata.json"
    try:
        raw = metadata_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return

    try:
        payload = json.loads(raw) if raw else {}
    except json.JSONDecodeError:
        return

    recorder_block = payload.setdefault(
        "recorder",
        {
            "name": "codetracer_python_recorder",
        },
    )
    if isinstance(recorder_block, dict):
        recorder_block.setdefault("name", "codetracer_python_recorder")
        if script:
            recorder_block["target_script"] = str(script)
        if test_framework:
            recorder_block["test_framework"] = test_framework
        version = _resolve_package_version()
        if version:
            recorder_block["version"] = version
    else:
        # Unexpected schema — bail out without mutating further.
        return

    metadata_path.write_text(json.dumps(payload), encoding="utf-8")


def _run_pytest(pytest_args: list[str]) -> int:
    """Run pytest with the given arguments and return its exit code."""
    try:
        import pytest
    except ImportError:
        sys.stderr.write("pytest is not installed. Install it with: pip install pytest\n")
        return 1

    return pytest.main(pytest_args)


def _run_unittest(unittest_args: list[str]) -> int:
    """Run unittest with the given arguments and return its exit code."""
    import unittest

    # unittest.main() expects args in sys.argv format
    old_argv = sys.argv
    sys.argv = ["unittest"] + unittest_args
    try:
        # Use exit=False to prevent SystemExit and get proper return
        program = unittest.main(module=None, exit=False)
        return 0 if program.result.wasSuccessful() else 1
    except SystemExit as e:
        return _system_exit_status(e)
    finally:
        sys.argv = old_argv


# Exit status of a script that dies of an uncaught exception, as CPython's
# own ``python script.py`` reports it; ``KeyboardInterrupt`` exits the way
# a shell reports a SIGINT death (128 + 2).
_UNCAUGHT_EXCEPTION_EXIT = 1
_KEYBOARD_INTERRUPT_EXIT = 130


def _system_exit_status(exc: SystemExit) -> int:
    """Return the process status CPython uses for a caught ``SystemExit``.

    ``sys.exit`` documents the mapping this helper implements:

    * ``None`` (including a bare ``sys.exit()``) is success, status 0.
    * An integer is the status itself. ``bool`` is a subclass of ``int``,
      so ``True`` and ``False`` become 1 and 0 as CPython treats them.
    * Any other object is printed to stderr and yields status 1.

    The three CLI paths that catch ``SystemExit`` (unittest fallback,
    recording disabled, and a recorded script) share this helper so they
    stay aligned with ``python script.py``.

    https://docs.python.org/3/library/sys.html#sys.exit
    """
    code = exc.code
    if code is None:
        return 0
    if isinstance(code, int):
        return code
    # CPython's handle_system_exit prints the object with a trailing
    # newline. Do that here: catching SystemExit keeps the interpreter
    # from printing it after the recorder has already decided the status.
    print(code, file=sys.stderr)
    with contextlib.suppress(OSError, ValueError):
        sys.stderr.flush()
    return 1


def _script_traceback(tb, script: Path):
    """Return *tb* without the recorder's own frames above *script*.

    The exception reaches the CLI through ``runpy``, so its traceback starts
    with this module's and ``runpy``'s frames.  ``python script.py`` would
    show none of them, and neither should the recorded program's stderr:
    the traceback is cut to start at the first frame running *script*.
    When no frame does (the script failed to compile, or was never found)
    ``None`` is returned and only the exception itself is printed -- again
    what ``python script.py`` prints.
    """
    try:
        target = script.resolve()
    except OSError:
        target = script
    while tb is not None:
        filename = tb.tb_frame.f_code.co_filename
        try:
            if Path(filename).resolve() == target:
                return tb
        except (OSError, ValueError):
            pass
        tb = tb.tb_next
    return None


def _report_uncaught_exception(exc: BaseException, script: Path) -> int:
    """Report *exc*, which ended *script*, while the recording still runs.

    Doing this before the session stops is what puts the failure in the
    trace: the traceback goes through ``sys.excepthook`` to ``sys.stderr``
    (captured as ``WriteStderr`` output, and still shown on the terminal),
    then the recorder appends the ``Error`` event naming the exception.
    Left to propagate, the exception would only be printed by the
    interpreter after the session had already been closed.

    Returns the exit status ``python script.py`` would have ended with.
    """
    # The default hook prints ``exc.__traceback__`` and ignores its ``tb``
    # argument when the exception already has one, so the trimmed traceback
    # is attached to the exception itself.  The innermost frame -- the
    # raising location the recorder reports -- is kept either way.
    tb = _script_traceback(exc.__traceback__, script)
    exc.__traceback__ = tb
    try:
        sys.excepthook(type(exc), exc, tb)
    except Exception:  # noqa: BLE001  # pragma: no cover - a broken user hook
        # A user-installed hook may raise anything; CPython then falls back
        # to the default printer, and so does this.
        traceback.print_exception(type(exc), exc, tb)
    # A closed or detached stderr must not stop the error being recorded.
    with contextlib.suppress(OSError, ValueError):
        sys.stderr.flush()
    record_uncaught_exception(exc)
    if isinstance(exc, KeyboardInterrupt):
        return _KEYBOARD_INTERRUPT_EXIT
    return _UNCAUGHT_EXCEPTION_EXIT


def _run_script(script: Path) -> int:
    """Run *script* as ``__main__`` and return its exit status.

    ``SystemExit`` propagates to the caller, which owns exit-code handling;
    any other exception escaping the script is reported into the trace by
    :func:`_report_uncaught_exception`.
    """
    try:
        runpy.run_path(str(script), run_name="__main__")
    except SystemExit:
        raise
    except BaseException as exc:  # noqa: BLE001 - whatever ends the script is reported
        return _report_uncaught_exception(exc, script)
    return 0


def _run_target_without_recording(config: RecorderCLIConfig) -> int:
    """Execute the target script / test runner without starting the recorder.

    Used when ``CODETRACER_PYTHON_RECORDER_DISABLED=1`` so callers can
    keep the recorder wrapper in their command without paying for trace
    capture.
    """
    sys.stderr.write(
        f"codetracer-python-recorder: recording disabled via {ENV_DISABLED}; "
        "running target without trace capture.\n"
    )
    old_argv = sys.argv
    if config.script:
        sys.argv = [str(config.script)] + config.script_args
    elif config.pytest_args is not None:
        sys.argv = ["pytest"] + config.pytest_args
    elif config.unittest_args is not None:
        sys.argv = ["unittest"] + config.unittest_args
    try:
        if config.pytest_args is not None:
            return _run_pytest(config.pytest_args)
        if config.unittest_args is not None:
            return _run_unittest(config.unittest_args)
        if config.script:
            try:
                runpy.run_path(str(config.script), run_name="__main__")
            except SystemExit as exc:
                return _system_exit_status(exc)
            return 0
        sys.stderr.write("No execution mode specified\n")
        return 1
    finally:
        sys.argv = old_argv


def main(argv: Iterable[str] | None = None) -> int:
    """Entry point for ``python -m codetracer_python_recorder``."""
    if argv is None:
        argv = sys.argv[1:]

    try:
        config = _parse_args(list(argv))
    except SystemExit:
        # argparse already printed a helpful message; propagate exit code.
        raise
    except Exception as exc:  # pragma: no cover - defensive guardrail
        sys.stderr.write(f"Failed to parse arguments: {exc}\n")
        return 2

    # P6.2: when ``--no-autoformat`` is on, surface the disable to the
    # runtime via the shared ``CT_AUTOFORMAT`` env var the autoformat
    # module reads.  We set the env var rather than threading a new
    # session option because:
    #   1. The Rust runtime's ``autoformat_enabled_by_env`` already
    #      respects this var (the JS recorder follows the same pattern).
    #   2. ``CT_AUTOFORMAT`` is the cross-recorder kill switch — a
    #      deployment can disable autoformat for Python, JS, and the
    #      replay-server's lazy fallback with one knob.
    # The flag's default is True so the env var stays untouched in the
    # common case — a deployment that sets ``CT_AUTOFORMAT=0`` globally
    # keeps working when users invoke the CLI without flags.  Only
    # explicit ``--no-autoformat`` actively flips the env var.
    # Setting this BEFORE the recording-disabled short-circuit is
    # deliberate so the user-facing kill switch composes correctly
    # with the env-var disable (the flag wins because it's more
    # specific to this invocation).
    if not config.autoformat:
        os.environ["CT_AUTOFORMAT"] = "0"

    # Per convention §5, CODETRACER_PYTHON_RECORDER_DISABLED short-
    # circuits to the un-instrumented target run.  This is the
    # recommended escape hatch for CI pipelines that want to A/B test
    # recorded vs unrecorded execution without changing the command
    # line, mirroring the JS recorder's CODETRACER_JS_RECORDER_DISABLED.
    if recording_disabled():
        return _run_target_without_recording(config)

    trace_dir = config.out_dir
    filter_specs = list(config.trace_filter)
    env_filter = os.getenv(ENV_TRACE_FILTER)
    if env_filter:
        filter_specs.insert(0, env_filter)
    policy_overrides = config.policy_overrides if config.policy_overrides else None

    # Determine execution mode and test framework
    test_framework: str | None = None
    if config.pytest_args is not None:
        test_framework = "pytest"
    elif config.unittest_args is not None:
        test_framework = "unittest"

    # Set up sys.argv for the execution
    old_argv = sys.argv
    if config.script:
        sys.argv = [str(config.script)] + config.script_args
    elif config.pytest_args is not None:
        sys.argv = ["pytest"] + config.pytest_args
    elif config.unittest_args is not None:
        sys.argv = ["unittest"] + config.unittest_args

    try:
        start(
            trace_dir,
            format=config.format,
            start_on_enter=config.activation_path,
            trace_filter=filter_specs or None,
            policy=policy_overrides,
            test_framework=test_framework if not config.no_framework_filters else None,
        )
    except Exception as exc:
        sys.stderr.write(f"Failed to start Codetracer session: {exc}\n")
        sys.argv = old_argv
        return 1

    snapshot = policy_snapshot()
    propagate_script_exit = bool(snapshot.get("propagate_script_exit"))

    def finish_recording(status: int | None) -> bool:
        """Close the trace; ``False`` when that failed (reported on stderr)."""
        finished = True
        try:
            flush()
        except Exception as exc:
            finished = False
            sys.stderr.write(f"Failed to flush Codetracer session: {exc}\n")
        finally:
            try:
                stop(exit_code=status)
            except Exception as exc:
                finished = False
                sys.stderr.write(f"Failed to stop Codetracer session: {exc}\n")
        _serialise_metadata(trace_dir, script=config.script, test_framework=test_framework)
        return finished

    def finish_before_exec() -> bool:
        nonlocal recorder_failed
        if not is_tracing():
            return False  # the program stopped the recording itself
        recorder_failed = not finish_recording(None)
        return True

    exec_guard = ExecGuard(finish_before_exec)

    exit_code: int | None = None
    uncaught_exception = False
    recorder_failed = False
    try:
        try:
            # Execute based on mode
            if config.pytest_args is not None:
                exit_code = _run_pytest(config.pytest_args)
            elif config.unittest_args is not None:
                exit_code = _run_unittest(config.unittest_args)
            elif config.script:
                exit_code = _run_script(config.script)
                uncaught_exception = exit_code != 0
            else:
                # Should not happen due to argument validation
                sys.stderr.write("No execution mode specified\n")
                exit_code = 1
        except SystemExit as exc:
            exit_code = _system_exit_status(exc)
    finally:
        try:
            with exec_guard.finishing():
                if exec_guard.ended_early:
                    warn_ended_early(exit_code)
                elif not finish_recording(exit_code):
                    recorder_failed = True
        finally:
            sys.argv = old_argv

    script_exit_code = exit_code if exit_code is not None else 0

    if recorder_failed:
        return 1

    # A script that died of an uncaught exception keeps the non-zero status
    # it has always had (the exception used to propagate out of this
    # function); only a script's own ``sys.exit`` status is subject to the
    # propagate-script-exit policy.
    if propagate_script_exit or uncaught_exception:
        return script_exit_code

    if script_exit_code != 0:
        sys.stderr.write(
            f"Script exited with status {script_exit_code}; returning 0. "
            "Use '--propagate-script-exit' to mirror the script exit code.\n"
        )

    return 0


__all__ = (
    "ENV_DISABLED",
    "ENV_OUT_DIR",
    "main",
    "recording_disabled",
    "resolve_out_dir",
    "RecorderCLIConfig",
)
