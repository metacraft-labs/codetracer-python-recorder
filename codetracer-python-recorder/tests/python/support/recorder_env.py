"""Where a test's child Python process finds ``codetracer_python_recorder``.

Several suites run the recorder as ``python -m codetracer_python_recorder``
in a child process. Which copy of the package that child imports depends on
how the suite is run:

``just test`` builds the extension in place first (``maturin develop``), so
the source tree carries a fresh compiled module. Those runs put the source
tree first on ``PYTHONPATH`` and test what was just built from it.

The repro build graph installs the wheel it built into the runtime
environment the tests run in and never builds the extension in place. A
source tree first on ``PYTHONPATH`` would hide that wheel: the child would
import the source package, whose compiled module is either missing
(``ModuleNotFoundError: No module named
'codetracer_python_recorder.codetracer_python_recorder'``) or, worse, a
stale one an earlier in-place build left behind. The graph's test actions
therefore set ``CODETRACER_PYTHON_RECORDER_TEST_INSTALLED=1``, and the
child then imports the installed wheel the graph built.

``verify-cli-convention-no-silent-skip.sh`` reads the same variable.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import MutableMapping

__all__ = ["INSTALLED_VARIABLE", "tests_use_installed_package", "with_recorder_on_path"]

INSTALLED_VARIABLE = "CODETRACER_PYTHON_RECORDER_TEST_INSTALLED"
"""Set to ``1`` to test the installed package rather than the source tree."""


def tests_use_installed_package(env: MutableMapping[str, str] | None = None) -> bool:
    """True when the run asks for the installed package (see the module doc)."""
    source = os.environ if env is None else env
    return source.get(INSTALLED_VARIABLE, "") == "1"


def with_recorder_on_path(
    env: MutableMapping[str, str], source_root: Path
) -> MutableMapping[str, str]:
    """Make ``env`` import the package under test, and return it.

    Prepends ``source_root`` to ``PYTHONPATH`` unless the run tests the
    installed package, in which case ``PYTHONPATH`` is left as it is.
    """
    if tests_use_installed_package(env):
        return env
    pythonpath = env.get("PYTHONPATH", "")
    root = str(source_root)
    env["PYTHONPATH"] = root if not pythonpath else os.pathsep.join([root, pythonpath])
    return env
