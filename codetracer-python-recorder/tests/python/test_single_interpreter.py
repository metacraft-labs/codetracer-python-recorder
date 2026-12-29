"""The recorder loads in one interpreter of a process only."""

from __future__ import annotations

import subprocess
import sys

PROGRAM = """
import sys
import codetracer_python_recorder

if sys.version_info >= (3, 13):
    import _interpreters as interpreters
    other = interpreters.create("legacy")
    run = interpreters.exec
else:
    import _xxsubinterpreters as interpreters
    other = interpreters.create(isolated=False)
    run = interpreters.run_string

# Print from inside: how a failure comes back differs between the versions.
run(other, '''
import sys
sys.path[:] = %r
try:
    import codetracer_python_recorder
except ImportError as error:
    print("refused:", error, flush=True)
else:
    print("loaded", flush=True)
''' % (sys.path,))

# The first interpreter goes on, also after a second import.
for name in [name for name in sys.modules if name.startswith("codetracer_python_recorder")]:
    del sys.modules[name]
import codetracer_python_recorder
print("tracing:", codetracer_python_recorder.is_tracing(), flush=True)
"""


def test_second_interpreter_is_refused() -> None:
    result = subprocess.run(
        [sys.executable, "-c", PROGRAM],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].startswith("refused:"), result.stdout + result.stderr
    assert "another interpreter" in lines[0]
    assert lines[1] == "tracing: False"
