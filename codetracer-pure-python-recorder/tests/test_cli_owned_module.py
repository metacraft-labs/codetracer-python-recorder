"""The CLI must refuse a ``trace.py`` that is not its own regular file
*before* executing it.

``codetracer_pure_python_recorder.cli`` loads the reference recorder from the
``trace.py`` that sits next to its package directory. A symlink in that place
would make it execute whatever file the link points to; checking ownership
only after ``exec_module`` is too late, because the foreign code has already
run by then. These tests stage a private copy of the real ``cli.py`` in a
temporary tree, put a ``trace.py`` beside it whose module body leaves a marker
file when executed, and drive ``_owned_reference()`` in a fresh interpreter.

Nothing in the checkout is modified: the staged tree lives in ``tmp_path``.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REAL_CLI = PACKAGE_ROOT / "src" / "codetracer_pure_python_recorder" / "cli.py"

# Module body of the staged ``trace.py``. Executing it creates the marker
# file named by the environment, so the test can tell whether the CLI ran it.
PAYLOAD = (
    "import os\n"
    "from pathlib import Path\n"
    "Path(os.environ['CT_TEST_EXECUTED_MARKER']).write_text('executed')\n"
    "def main(argv=None):\n"
    "    return None\n"
)

# Driver run in a fresh interpreter: import the staged package and ask it for
# its owned reference module. Prints ``loaded`` or ``refused: <message>``.
DRIVER = (
    "import sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "from codetracer_pure_python_recorder import cli\n"
    "try:\n"
    "    module = cli._owned_reference()\n"
    "except ImportError as error:\n"
    "    assert cli._reference is None\n"
    "    assert cli._REFERENCE_NAME not in sys.modules\n"
    "    print('refused:', error)\n"
    "else:\n"
    "    assert callable(module.main)\n"
    "    print('loaded')\n"
)


def _stage_package(root: Path) -> Path:
    """Copy the real CLI into ``root/src`` and return that ``src`` directory."""
    src = root / "src"
    package = src / "codetracer_pure_python_recorder"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    shutil.copy2(REAL_CLI, package / "cli.py")
    return src


def _run_driver(src: Path, marker: Path) -> subprocess.CompletedProcess:
    environment = dict(
        os.environ,
        CT_TEST_EXECUTED_MARKER=str(marker),
        PYTHONDONTWRITEBYTECODE="1",
    )
    return subprocess.run(
        [sys.executable, "-c", DRIVER, str(src)],
        capture_output=True,
        text=True,
        env=environment,
        timeout=60,
        check=True,
    )


def _symlink_or_skip(link: Path, target: "Path | str") -> None:
    """Create ``link`` pointing at ``target``, or skip where symlinks are unavailable.

    Only the creation is guarded (Windows without symlink privilege raises
    ``OSError`` here); a failure in the code under test still fails the test.
    """
    try:
        link.symlink_to(target)
    except OSError as exc:  # pragma: no cover - platform dependent branch
        pytest.skip(f"symlinks unavailable: {exc}")


@pytest.fixture
def staged(tmp_path: Path):
    root = tmp_path.resolve()
    return _stage_package(root), root / "executed.marker"


def test_regular_owned_module_is_loaded(staged):
    """Control: a regular ``trace.py`` in the owned place is executed and used."""
    src, marker = staged
    (src / "trace.py").write_text(PAYLOAD)

    result = _run_driver(src, marker)

    assert result.stdout.strip() == "loaded", result.stdout + result.stderr
    assert marker.read_text() == "executed"


def test_symlinked_owned_module_is_refused_before_execution(staged, tmp_path):
    """A ``trace.py`` symlink is refused and its target is never executed."""
    src, marker = staged
    foreign = tmp_path / "foreign_trace.py"
    foreign.write_text(PAYLOAD)
    _symlink_or_skip(src / "trace.py", foreign)

    result = _run_driver(src, marker)

    assert not marker.exists(), "the symlinked trace module was executed"
    assert result.stdout.startswith("refused:"), result.stdout + result.stderr


def test_relative_symlink_inside_the_package_is_refused(staged):
    """Even a link whose target stays inside the staged tree is refused."""
    src, marker = staged
    (src / "real_trace.py").write_text(PAYLOAD)
    _symlink_or_skip(src / "trace.py", "real_trace.py")

    result = _run_driver(src, marker)

    assert result.stdout.startswith("refused:"), result.stdout + result.stderr
    assert not marker.exists(), "the symlinked trace module was executed"


def test_non_regular_owned_module_is_refused(staged):
    """A directory named ``trace.py`` is refused, not handed to the loader."""
    src, marker = staged
    (src / "trace.py").mkdir()

    result = _run_driver(src, marker)

    assert result.stdout.startswith("refused:"), result.stdout + result.stderr
    assert not marker.exists()


def test_missing_owned_module_is_reported_as_missing(staged):
    """An absent ``trace.py`` keeps its existing ``missing`` diagnostic."""
    src, marker = staged

    result = _run_driver(src, marker)

    assert result.stdout.startswith("refused:"), result.stdout + result.stderr
    assert "missing" in result.stdout
    assert not marker.exists()
