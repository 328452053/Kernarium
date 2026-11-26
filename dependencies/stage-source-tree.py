#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Write the committed contents of a Git tree into an empty directory.

A checkout applies the live repository's attributes and configuration to what
it writes: a working-tree encoding, an end-of-line conversion, an ident
expansion or a smudge filter changes bytes the tree does not hold, and a
different checkout of the same tree then builds a different library. This
reads each blob as it is stored and writes those bytes, with the mode (644 or
755) and the link target the tree records, so the result is a function of the
tree alone. A submodule entry becomes an empty directory, as a checkout leaves
it.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import os
import subprocess
import sys
from pathlib import Path


# Nothing of the caller's or the host's Git configuration reaches these
# commands, though none of them reads an attribute.
ENVIRONMENT = {
    key: value
    for key, value in os.environ.items()
    if not key.startswith("GIT_")
}
ENVIRONMENT.update(
    GIT_CONFIG_GLOBAL=os.devnull,
    GIT_CONFIG_SYSTEM=os.devnull,
    GIT_CONFIG_NOSYSTEM="1",
    GIT_TERMINAL_PROMPT="0",
)
GIT_TIMEOUT_SECONDS = 600


def git(repository: Path, *arguments: str) -> bytes:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        env=ENVIRONMENT,
        timeout=GIT_TIMEOUT_SECONDS,
    ).stdout


def entries(repository: Path, tree: str) -> list[tuple[str, str, str, str]]:
    """(mode, type, object, path) of every entry below TREE."""
    listed = git(repository, "ls-tree", "-r", "-z", "--full-tree", tree)
    found = []
    for record in listed.split(b"\0"):
        if not record:
            continue
        header, _, path = record.partition(b"\t")
        mode, kind, name = header.decode("ascii").split(" ")
        found.append((mode, kind, name, os.fsdecode(path)))
    return found


def checked(path: str) -> Path:
    """PATH as a relative path that stays below the destination."""
    parts = Path(path).parts
    if (
        not parts
        or Path(path).is_absolute()
        or ".." in parts
        or ".git" in parts
    ):
        raise SystemExit(f"the tree names an unsafe path: {path!r}")
    return Path(*parts)


def stage(repository: Path, tree: str, destination: Path) -> int:
    if not destination.is_dir() or any(destination.iterdir()):
        raise SystemExit(f"{destination} is not an empty directory")
    wanted = entries(repository, tree)
    reader = subprocess.Popen(
        ["git", "-C", str(repository), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=ENVIRONMENT,
    )
    assert reader.stdin is not None and reader.stdout is not None
    count = 0
    try:
        for mode, kind, name, path in wanted:
            relative = checked(path)
            target = destination / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            if kind == "commit":
                target.mkdir(exist_ok=True)
                continue
            if kind != "blob":
                raise SystemExit(f"{path}: an unexpected {kind} entry")
            reader.stdin.write(name.encode("ascii") + b"\n")
            reader.stdin.flush()
            header = reader.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise SystemExit(f"{path}: cannot read blob {name}")
            data = reader.stdout.read(int(header[2]))
            if len(data) != int(header[2]) or reader.stdout.read(1) != b"\n":
                raise SystemExit(f"{path}: blob {name} was cut short")
            if mode == "120000":
                os.symlink(os.fsdecode(data), target)
            elif mode in ("100644", "100755"):
                target.write_bytes(data)
                target.chmod(0o755 if mode == "100755" else 0o644)
            else:
                raise SystemExit(f"{path}: an unexpected mode {mode}")
            count += 1
    finally:
        reader.stdin.close()
        reader.stdout.close()
        reader.wait()
    return count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("tree")
    parser.add_argument("destination", type=Path)
    arguments = parser.parse_args()
    count = stage(arguments.repository, arguments.tree, arguments.destination)
    print(f"staged {count} files of {arguments.tree}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
