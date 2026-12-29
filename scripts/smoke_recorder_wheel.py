#!/usr/bin/env python3
"""Install a built wheel in a clean environment and record a script with it.

Run once per interpreter given. `--help` alone would pass for a wheel whose
command line `ct record` cannot use, so this records with `--out-dir`, the way
`ct record` does, and requires a recording.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

PROGRAM = "def add(a, b):\n    return a + b\n\nprint('sum', add(20, 22))\n"


def run(*command: str | Path, cwd: Path) -> str:
    """Run *command* and return its output; raise with that output if it fails."""
    # PYTHONPATH could make the import find something other than the wheel.
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    result = subprocess.run(
        [str(part) for part in command],
        check=False,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"{command} exited {result.returncode}:\n{result.stdout}")
    return result.stdout


def smoke(interpreter: str, wheel_dir: Path) -> None:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temp:
        root = Path(temp).resolve()
        abi = run(
            interpreter, "-c", "import sys; print('cp%d%d' % sys.version_info[:2])", cwd=root
        ).strip()
        wheels = sorted(wheel_dir.glob(f"*-{abi}-{abi}-*.whl"))
        if len(wheels) != 1:
            raise RuntimeError(f"expected one {abi} wheel in {wheel_dir}, found {wheels}")
        version = wheels[0].name.split("-")[1]

        run(interpreter, "-m", "venv", root / "venv", cwd=root)
        python = root / "venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        run(python, "-m", "pip", "install", "--quiet", wheels[0], cwd=root)

        module = (python, "-m", "codetracer_python_recorder")
        reported = run(*module, "--version", cwd=root)
        if version not in reported.split():
            raise RuntimeError(f"wheel {version} reports {reported!r}")

        script = root / "sample.py"
        script.write_text(PROGRAM, encoding="utf-8")
        output = run(*module, "--out-dir", root / "out", script, cwd=root)
        if "sum 42" not in output:
            raise RuntimeError(f"the recorded script's output is missing:\n{output}")
        recordings = [path for path in (root / "out").glob("*.ct") if path.stat().st_size]
        if len(recordings) != 1:
            raise RuntimeError(f"expected one recording, found {recordings}:\n{output}")
        print(f"{wheels[0].name}: recorded {recordings[0].name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel-dir", type=Path, required=True)
    parser.add_argument("interpreters", nargs="+")
    args = parser.parse_args()
    for interpreter in args.interpreters:
        try:
            smoke(interpreter, args.wheel_dir.resolve())
        except RuntimeError as error:
            print(f"::error::{interpreter}: {error}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
