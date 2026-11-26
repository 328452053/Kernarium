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


def seed_root(steam: Path) -> Path:
    """The seed's real directory; everything the assembly writes must resolve below it."""
    if steam.is_symlink():
        raise RuntimeError(f"the seed root is a link: {steam}")
    return steam.resolve(strict=True)


def resolves_inside(root: Path, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root)
    except (OSError, RuntimeError):
        return False


def contain(root: Path, destination: Path, name: str, origin: str) -> None:
    """Refuse a member whose parent directory, as links made so far resolve it, leaves the seed.

    A link an earlier member created may point anywhere, so a later member must
    not be written through it. A link's own target text is only data.
    """
    if not resolves_inside(root, destination.parent):
        raise RuntimeError(f"{origin}: {name} would be written outside the seed")


def extract_package(archive: Path, steam: Path, entries: dict[str, Entry] | None = None) -> None:
    """Extract one zip package the way Valve's updater would: modes kept, links restored.

    `entries` collects what the installed-files list records of each member.
    """
    root = seed_root(steam)
    with zipfile.ZipFile(archive) as package:
        for member in package.infolist():
            relative = safe_member(member.filename)
            if not relative.parts:
                continue
            destination = steam.joinpath(*relative.parts)
            contain(root, destination, member.filename, archive.name)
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


def extract_runtime(archive: Path, steam: Path) -> None:
    """Extract the runtime tarball with the modes and links it carries, below the seed only.

    Each member is checked when it is reached, after the members before it
    were written, so a link an earlier member made cannot carry a later one out.
    """
    root = seed_root(steam)

    def relative(name: str) -> PurePosixPath:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts:
            raise RuntimeError(f"{archive.name}: unsafe path {name}")
        return path

    with tarfile.open(archive) as runtime:
        def checked():
            for member in runtime:
                parts = relative(member.name).parts
                if parts:
                    destination = steam.joinpath(*parts)
                    contain(root, destination, member.name, archive.name)
                    # tarfile opens a file, and sets the mode, owner and time of a
                    # directory, through a link already at the name. Only a link
                    # member replaces one (it removes the old entry first).
                    if not member.issym() and destination.is_symlink():
                        raise RuntimeError(f"{archive.name}: {member.name} would be written through a link")
                if member.islnk():
                    target = relative(member.linkname)
                    if not resolves_inside(root, steam.joinpath(*target.parts)):
                        raise RuntimeError(f"{archive.name}: {member.name} links outside the seed")
                yield member

        runtime.extractall(steam, members=checked(), filter="fully_trusted")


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
    extract_runtime(inputs / "steam-runtime.tar.xz", steam)
    # Links are not followed: a file reached through one is not the seed's.
    for directory, _, names in os.walk(steam, followlinks=False):
        for name in names:
            path = Path(directory) / name
            if path.is_symlink() or not path.is_file():
                continue
            with path.open("rb") as stream:
                magic = stream.read(4)
            if magic == b"\x7fELF" or magic.startswith(b"#!"):
                path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    root = seed_root(steam)

    def guard(path: Path) -> Path:
        # A package may have made any of these names a link that leaves the seed.
        if not resolves_inside(root, path):
            raise RuntimeError(f"the seed's {path.relative_to(steam)} resolves outside the seed")
        return path

    package = guard(steam / "package")
    package.mkdir(exist_ok=True)
    # A client on Valve's default channel has no beta file; any other names its channel.
    if receipt["steam_channel"]:
        guard(package / "beta").write_text(receipt["steam_channel"] + "\n")
    # The tracked manifest is the lock's pin, byte for byte, and the list of what
    # the updater installed from it is what makes the client skip the download.
    name = receipt["steam_manifest_name"]
    guard(package / f"{name}.manifest").write_bytes(
        (Path(__file__).resolve().parent / "steam-client.manifest").read_bytes())
    guard(package / f"{name}.installed").write_text(installed_listing(entries))
    if not (steam / "steamrt64/steam").is_file():
        raise RuntimeError("Steam seed is missing the native x86-64 steamrt client")
    # The image launches the native client directly. Keep Valve's own selector
    # consistent with that choice for anyone who runs steam.sh by hand.
    guard(steam / ".steam-enable-steamrt64-client").touch()
    guard(steam / "compatibilitytools.d").mkdir(exist_ok=True)
    # The client's own pressure-vessel runtime provides the library; the pinned
    # runtime tarball is the fallback for a manifest that carries none.
    pattern = "files/lib/x86_64-linux-gnu/libibus-1.0.so.5.*"
    ibus = (list(steam.glob(f"steamrt64/pv-runtime/steam-runtime-steamrt/*/{pattern}"))
            or list(steam.glob(f"steam-runtime-steamrt-amd64/**/{pattern}")))
    if len(ibus) != 1:
        raise RuntimeError("Steam client runtime must contain one libibus provider")
    shim = guard(steam / "lib/x86_64-linux-gnu/libibus-1.0.so.5")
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
