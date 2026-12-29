#!/usr/bin/env python3
"""Check a recorder release: its tag, and the exact set of wheels to publish.

A file uploaded to PyPI can never be replaced, so a missing, extra or
mislabelled file has to stop the release before the upload. The set is the
platforms of 0.3.0 on PyPI; there is no sdist, since it cannot build on its own
(the crate path-depends on the trace-format sibling repositories).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from check_recorder_version import PYPROJECT, _read_version

PACKAGE = "codetracer_python_recorder"
PYTHONS = ("cp312", "cp313")
# One pattern per platform. A wheel file name carries its platform tags joined
# by dots (https://packaging.python.org/en/latest/specifications/binary-distribution-format/).
PLATFORMS = {
    "Linux x86-64": r"manylinux_2_17_x86_64(\.manylinux2014_x86_64)?",
    "Linux ARM64": r"manylinux_2_17_aarch64(\.manylinux2014_aarch64)?",
    "macOS ARM64": r"macosx_11_0_arm64",
    # maturin's default deployment target for x86_64 macOS, as 0.3.0's wheel.
    "macOS x86-64": r"macosx_10_12_x86_64",
    "Windows x86-64": r"win_amd64",
}


def wheel_problems(names: list[str], version: str) -> list[str]:
    """What is wrong with *names* as the files of release *version*."""
    problems = []
    unexpected = set(names)
    for python in PYTHONS:
        for platform, tag in PLATFORMS.items():
            pattern = re.compile(
                rf"{PACKAGE}-{re.escape(version)}-{python}-{python}-{tag}\.whl"
            )
            matches = [name for name in names if pattern.fullmatch(name)]
            unexpected.difference_update(matches)
            if len(matches) != 1:
                problems.append(f"{platform}, {python}: expected 1 wheel, found {len(matches)}")
    problems += [f"unexpected file: {name}" for name in sorted(unexpected)]
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tag", help="release tag that must name the package version")
    parser.add_argument("--wheel-dir", type=Path, help="directory holding the files to publish")
    args = parser.parse_args(argv)
    if args.tag is None and args.wheel_dir is None:
        parser.error("nothing to check: give --tag or --wheel-dir")

    version = _read_version(PYPROJECT, "project")
    problems = []
    if args.tag is not None and args.tag != f"recorder-v{version}":
        problems.append(f"tag {args.tag!r} does not name version {version}")
    if args.wheel_dir is not None:
        names = [path.name for path in args.wheel_dir.iterdir()]
        problems += wheel_problems(names, version)
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
