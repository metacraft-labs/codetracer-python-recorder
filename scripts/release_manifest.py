#!/usr/bin/env python3
"""Each build leg's SHA256 manifest of its release files, and the publish jobs' comparison.

`write` runs at the end of a build leg: one `sha256sum`-format line per file
the leg uploads. `check` runs in a publish job, after the download and before
the upload: the files to publish must be exactly the union of the manifests,
byte for byte. So a file that changed, appeared or went missing between the
build and the publication stops the release, wherever that happened. The
manifests travel as artefacts of their own, apart from the files they describe.

The standard library only: this runs in jobs that install nothing.
"""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def files_of(directory: Path) -> dict[str, str]:
    return {path.name: digest(path) for path in sorted(directory.iterdir()) if path.is_file()}


def read_manifests(directory: Path) -> tuple[dict[str, str], list[str]]:
    """The union of every manifest in *directory*, and what is wrong with them."""
    entries: dict[str, str] = {}
    problems: list[str] = []
    manifests = sorted(directory.rglob("*.sha256"))
    if not manifests:
        problems.append(f"no manifest in {directory}")
    for manifest in manifests:
        for number, line in enumerate(manifest.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            sha, sep, name = line.partition("  ")
            if not sep or len(sha) != 64 or "/" in name or "\\" in name:
                problems.append(f"{manifest.name}:{number}: not a `<sha256>  <file name>` line")
                continue
            if name in entries:
                problems.append(f"{name} is in more than one manifest")
            entries[name] = sha
    return entries, problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    write = sub.add_parser("write", help="write the manifest of a leg's files")
    write.add_argument("--wheel-dir", type=Path, required=True)
    write.add_argument("--out", type=Path, required=True)
    check = sub.add_parser("check", help="compare downloaded files with the manifests")
    check.add_argument("--wheel-dir", type=Path, required=True)
    check.add_argument("--manifest-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "write":
        files = files_of(args.wheel_dir)
        if not files:
            print(f"::error::no files in {args.wheel_dir}", file=sys.stderr)
            return 1
        args.out.write_text("".join(f"{sha}  {name}\n" for name, sha in files.items()), encoding="utf-8")
        print(args.out.read_text(encoding="utf-8"), end="")
        return 0

    expected, problems = read_manifests(args.manifest_dir)
    actual = files_of(args.wheel_dir)
    for name in sorted(set(expected) | set(actual)):
        if name not in actual:
            problems.append(f"{name}: in a manifest, not downloaded")
        elif name not in expected:
            problems.append(f"{name}: downloaded, in no manifest")
        elif expected[name] != actual[name]:
            problems.append(f"{name}: sha256 {actual[name]} is not the build's {expected[name]}")
    for problem in problems:
        print(f"::error::{problem}", file=sys.stderr)
    if not problems:
        print(f"{len(actual)} files match the build legs' manifests")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
