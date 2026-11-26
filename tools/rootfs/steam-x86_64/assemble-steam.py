#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Assemble the verified x86-64 Steam client seed: the tree the seed image holds.

The seed is Valve's client as its updater would have left it: the files of
every package the pinned manifest names, the manifest itself and the list of
installed files beside it, so the client finds its installation complete and
downloads nothing. It is one release behind the channel's current
publication when Valve has published since, and the client then updates
itself in the data disk's overlay.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import calendar
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import tarfile
import zipfile

# The updater's own record of an installation, `package/<manifest>.installed`:
# one `path,size;mtime;crc32` line per installed entry in ASCII-uppercase path
# order, then a footer whose digest covers the lines above it. A directory has
# size -1 and a trailing slash, a link size -2, and a link's checksum is that
# of its target text.
INSTALLED_FORMAT = (("OSVER", "-184"), ("VERSION", "3"))
# Valve stamps its packages in Pacific time and its updater records the stamp
# eight hours on, whatever the date.
PACKAGE_TIME_OFFSET = 8 * 3600

Entry = tuple[int, int, int]


def safe_member(name: str) -> PurePosixPath:
    # Valve's packages name their directories and links with backslashes, and
    # its own updater reads a backslash as a path separator.
    path = PurePosixPath(name.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts:
        raise RuntimeError(f"unsafe Steam package path: {name}")
    return path


def extract_package(archive: Path, steam: Path, entries: dict[str, Entry] | None = None) -> None:
    """Extract one zip package the way Valve's updater would: modes kept, links restored.

    `entries` collects what the installed-files list records of each member.
    """
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            relative = safe_member(member.filename)
            destination = steam.joinpath(*relative.parts)
            mode = member.external_attr >> 16
            stamp = calendar.timegm(member.date_time) + PACKAGE_TIME_OFFSET
            if member.is_dir() or member.filename.endswith("\\") or stat.S_ISDIR(mode):
                destination.mkdir(parents=True, exist_ok=True)
                if entries is not None:
                    entries[relative.as_posix() + "/"] = (-1, stamp, 0)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                destination.unlink(missing_ok=True)
                os.symlink(package.read(member).decode("utf-8"), destination)
                if entries is not None:
                    entries[relative.as_posix()] = (-2, stamp, member.CRC)
                continue
            if destination.is_symlink():
                destination.unlink()
            with package.open(member) as source, destination.open("wb") as output:
                while chunk := source.read(1 << 20):
                    output.write(chunk)
            if mode & 0o777:
                destination.chmod(mode & 0o777)
            if entries is not None:
                entries[relative.as_posix()] = (member.file_size, stamp, member.CRC)


def installed_listing(entries: dict[str, Entry]) -> str:
    """The text of an installed-files list for these entries."""
    lines = "".join(f"{path},{size};{stamp};{crc}\n"
                    for path, (size, stamp, crc) in sorted(entries.items(), key=lambda item: item[0].upper()))
    body = lines + "".join(f"{key}={value}\n" for key, value in INSTALLED_FORMAT)
    return body + f"SHA1={hashlib.sha1(body.encode()).hexdigest().upper()}\n"


def assemble(inputs: Path, steam: Path) -> None:
    receipt = json.loads((inputs / "inputs.json").read_text())
    steam.mkdir(parents=True)
    entries: dict[str, Entry] = {}
    for entry in receipt["payloads"]:
        archive = Path(entry["file"])
        if archive.parent != inputs / "steam-packages":
            continue
        with archive.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != entry["sha256"]:
                raise RuntimeError(f"Steam package changed: {archive.name}")
        extract_package(archive, steam, entries)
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
    # The tracked manifest is the lock's pin, byte for byte, and the list of what
    # the updater installed from it is what makes the client skip the download.
    name = receipt["steam_manifest_name"]
    (package / f"{name}.manifest").write_bytes(
        (Path(__file__).resolve().parent / "steam-client.manifest").read_bytes())
    (package / f"{name}.installed").write_text(installed_listing(entries))
    if not (steam / "steamrt64/steam").is_file():
        raise RuntimeError("Steam seed is missing the native x86-64 steamrt client")
    # The image launches the native client directly. Keep Valve's own selector
    # consistent with that choice for anyone who runs steam.sh by hand.
    (steam / ".steam-enable-steamrt64-client").touch()
    (steam / "compatibilitytools.d").mkdir(exist_ok=True)
    # The client's own pressure-vessel runtime provides the library; the pinned
    # runtime tarball is the fallback for a manifest that carries none.
    pattern = "files/lib/x86_64-linux-gnu/libibus-1.0.so.5.*"
    ibus = (list(steam.glob(f"steamrt64/pv-runtime/steam-runtime-steamrt/*/{pattern}"))
            or list(steam.glob(f"steam-runtime-steamrt-amd64/**/{pattern}")))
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
