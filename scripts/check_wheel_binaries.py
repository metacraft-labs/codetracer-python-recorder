#!/usr/bin/env python3
"""Check the libraries inside a build leg's wheels, not only the wheels' names.

A wheel's name states a processor and a minimum macOS version; nothing makes the
library inside agree with it. The legs that cannot run their own wheels would
not notice. This reads every library in each wheel: its processor, and on macOS
also the minimum macOS version it was linked for and the symbols it leaves for
the loader to find, which may only be Python's. (maturin links macOS modules
with `-undefined dynamic_lookup`, so an archive built for another processor is
skipped by the linker and its functions are missing only when the module loads.)

The macOS checks run Apple's lipo, otool and nm, so they need a Mac.
"""

from __future__ import annotations

import argparse
import re
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

# For each leg: the platform its wheels' names must state, and the library's
# processor as lipo names it, or as an ELF header does (e_machine).
LEGS = {
    "macos-aarch64": (r"macosx_(\d+)_(\d+)_arm64", "arm64"),
    "macos-x86_64": (r"macosx_(\d+)_(\d+)_x86_64", "x86_64"),
    "linux-aarch64": (r"manylinux\w*_aarch64", 183),
    "linux-x86_64": (r"manylinux\w*_x86_64", 62),
}


def elf_machine(header: bytes) -> int | None:
    """e_machine of a little-endian ELF file, None for anything else."""
    if len(header) < 20 or header[:4] != b"\x7fELF" or header[5] != 1:
        return None
    return struct.unpack_from("<H", header, 18)[0]


def minimum_macos(load_commands: str) -> tuple[int, int] | None:
    """The minimum macOS version in `otool -l` output, None unless exactly one is there."""
    found = []
    for command in re.split(r"^Load command \d+$", load_commands, flags=re.MULTILINE):
        # Other load commands have a `version` too, so the command is read first.
        if re.search(r"^\s*cmd LC_BUILD_VERSION$", command, re.MULTILINE):
            field = "minos"
        elif re.search(r"^\s*cmd LC_VERSION_MIN_MACOSX$", command, re.MULTILINE):
            field = "version"
        else:
            continue
        version = re.search(rf"^\s*{field} (\d+)\.(\d+)", command, re.MULTILINE)
        found.append((int(version[1]), int(version[2])) if version else None)
    return found[0] if len(found) == 1 else None


def loader_symbols(symbols: str) -> tuple[list[str], list[str]]:
    """The symbols `nm -m` says only the loader can find: Python's, and the others."""
    # LLVM's nm can say more in the first brackets: "(undefined [lazy bound])".
    names = sorted(re.findall(r"\(undefined[^)]*\).* (\S+) \(dynamically looked up\)", symbols))
    pythons = [name for name in names if re.match(r"__?Py", name)]
    return pythons, [name for name in names if name not in pythons]


def macos_problems(archs: str, load_commands: str, symbols: str, processor: str, highest: tuple[int, int]) -> list[str]:
    problems = []
    if archs.split() != [processor]:
        problems.append(f"built for {archs.strip() or 'nothing'}, not {processor}")
    minimum = minimum_macos(load_commands)
    if minimum is None:
        problems.append("no single minimum macOS version found")
    elif minimum > highest:
        problems.append("needs macOS %d.%d, its wheel's name says %d.%d" % (*minimum, *highest))
    pythons, missing = loader_symbols(symbols)
    if not pythons:
        # A Python module always leaves some, so nm's output was not understood.
        problems.append("nm shows no Python symbol left to the loader, so missing functions would not be seen")
    if missing:
        problems.append(f"{len(missing)} functions are missing from it, such as {missing[0]}")
    return problems


def tool(*command: str) -> str:
    return subprocess.run(command, check=True, stdout=subprocess.PIPE, text=True).stdout


def wheel_binary_problems(wheel: Path, leg: str) -> list[str]:
    platform, processor = LEGS[leg]
    tags = [re.fullmatch(platform, tag) for tag in wheel.stem.split("-")[-1].split(".")]
    if not all(tags):
        return [f"{wheel.name}: not a wheel of {leg}"]
    problems = []
    with zipfile.ZipFile(wheel) as archive, tempfile.TemporaryDirectory() as temp:
        libraries = [name for name in archive.namelist() if re.search(r"\.(so|dylib)(\.|$)", name)]
        if not libraries:
            problems.append("no library in it")
        for name in libraries:
            if isinstance(processor, int):
                machine = elf_machine(archive.read(name)[:20])
                found = [] if machine == processor else [f"e_machine is {machine}, not {processor}"]
            else:
                path = archive.extract(name, temp)
                highest = (int(tags[0][1]), int(tags[0][2]))
                found = macos_problems(
                    tool("lipo", "-archs", path), tool("otool", "-l", path), tool("nm", "-m", path), processor, highest
                )
            problems += [f"{name}: {problem}" for problem in found]
    return [f"{wheel.name}: {problem}" for problem in problems]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--leg", choices=sorted(LEGS), required=True)
    parser.add_argument("--wheel-dir", type=Path, required=True)
    args = parser.parse_args()
    wheels = sorted(args.wheel_dir.glob("*.whl"))
    problems = [] if wheels else [f"no wheel in {args.wheel_dir}"]
    for wheel in wheels:
        found = wheel_binary_problems(wheel, args.leg)
        problems += found
        if not found:
            print(f"{wheel.name}: its libraries fit {args.leg}")
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
