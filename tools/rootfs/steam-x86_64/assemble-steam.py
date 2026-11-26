#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Assemble the verified x86-64 Steam client seed: the tree the seed image holds.

The seed is Valve's client as its updater would have left it. It is one release
behind the channel's current publication, and the client updates itself in the
data disk's overlay.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile
import zipfile


def safe_member(name: str) -> PurePosixPath:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts:
        raise RuntimeError(f"unsafe Steam package path: {name}")
    return path


def extract_package(archive: Path, steam: Path) -> None:
    """Extract one zip package the way `unzip -o` would: modes kept, links restored."""
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            relative = safe_member(member.filename)
            destination = steam.joinpath(*relative.parts)
            mode = member.external_attr >> 16
            if member.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                destination.unlink(missing_ok=True)
                os.symlink(package.read(member).decode("utf-8"), destination)
                continue
            if destination.is_symlink():
                destination.unlink()
            with package.open(member) as source, destination.open("wb") as output:
                while chunk := source.read(1 << 20):
                    output.write(chunk)
            if mode & 0o777:
                destination.chmod(mode & 0o777)


def assemble(inputs: Path, steam: Path) -> None:
    receipt = json.loads((inputs / "inputs.json").read_text())
    steam.mkdir(parents=True)
    for entry in receipt["payloads"]:
        archive = Path(entry["file"])
        if archive.parent != inputs / "steam-packages":
            continue
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise RuntimeError(f"Steam package changed: {archive.name}")
        extract_package(archive, steam)
    with tarfile.open(inputs / "steam-runtime.tar.xz") as runtime:
        runtime.extractall(steam, filter="fully_trusted")
    for path in steam.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as stream:
            magic = stream.read(4)
        if magic == b"\x7fELF" or magic.startswith(b"#!"):
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    package = steam / "package"
    package.mkdir(exist_ok=True)
    # A client on Valve's default channel has no beta file; any other names its channel.
    if receipt["steam_channel"]:
        (package / "beta").write_text(receipt["steam_channel"] + "\n")
    # The tracked manifest is the lock's pin, byte for byte.
    (package / f"{receipt['steam_manifest_name']}.manifest").write_bytes(
        (Path(__file__).resolve().parent / "steam-client.manifest").read_bytes())
    # The native updater owns its .installed manifest and first-run state.
    if not (steam / "steamrt64/steam").is_file():
        raise RuntimeError("Steam seed is missing the native x86-64 steamrt client")
    # The image launches the native client directly. Keep Valve's own selector
    # consistent with that choice for anyone who runs steam.sh by hand.
    (steam / ".steam-enable-steamrt64-client").touch()
    (steam / "compatibilitytools.d").mkdir(exist_ok=True)
    ibus = list(steam.glob("steam-runtime-steamrt-amd64/**/files/lib/x86_64-linux-gnu/libibus-1.0.so.5.*"))
    if len(ibus) != 1:
        raise RuntimeError("Steam client runtime must contain one libibus provider")
    shim = steam / "lib/x86_64-linux-gnu/libibus-1.0.so.5"
    shim.parent.mkdir(parents=True, exist_ok=True)
    if not shim.exists():
        shim.symlink_to(os.path.relpath(ibus[0], shim.parent))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--steam", required=True, type=Path)
    options = parser.parse_args()
    assemble(options.inputs.resolve(strict=True), options.steam.absolute())


if __name__ == "__main__":
    main()
