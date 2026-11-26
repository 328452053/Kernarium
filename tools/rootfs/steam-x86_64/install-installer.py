#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Place Valve's installer in the system tree: the one file of Valve's the image carries.

The installer is the native client binary, `steamrt64/steam`. Its own updater
downloads and installs the rest of the client on the first start, so the image
holds no other file of Valve's. The binary comes out of the one package the
lock pins, is checked against the lock's digest, and is written below the
tree's `usr/share/uml-steam/installer`, through no link. The build runs this as
root on a package Valve serves, so every directory it creates or uses must be
a real directory inside the tree.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import os
from pathlib import Path
import stat
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steam_inputs as lockfile  # noqa: E402

INSTALLER_DIRECTORY = "usr/share/uml-steam/installer"


def real_directory(path: Path) -> None:
    """`path` is a directory and not a link, created with mode 0755 if absent."""
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        path.mkdir(mode=0o755)
        path.chmod(0o755)
        return
    if not stat.S_ISDIR(mode):
        raise RuntimeError(f"{path} is a link or not a directory")


def install(inputs: Path, root: Path) -> Path:
    lock = lockfile.read_lock()
    if root.is_symlink() or not root.is_dir():
        raise RuntimeError(f"the image tree is not a real directory: {root}")
    root = root.resolve(strict=True)
    package = inputs / "steam-installer" / lock["steam_installer_package"]
    if package.is_symlink() or not package.is_file():
        raise RuntimeError(f"the installer package is missing: {package}")
    if lockfile.sha256_file(package) != lock["steam_installer_package_sha256"]:
        raise RuntimeError("the installer package is not the one the lock pins")
    data = lockfile.read_installer_member(package, lock["steam_installer_member"])
    lockfile.check_installer_member(data, lock)
    target = root
    for part in Path(INSTALLER_DIRECTORY, lock["steam_installer_member"]).parts[:-1]:
        target = target / part
        real_directory(target)
    target = target / Path(lock["steam_installer_member"]).name
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o755)
    with os.fdopen(descriptor, "wb") as output:
        output.write(data)
    target.chmod(0o755)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path, help="the prepared inputs directory")
    parser.add_argument("--root", required=True, type=Path, help="the system image's tree")
    arguments = parser.parse_args()
    target = install(arguments.inputs.resolve(strict=True), arguments.root)
    print(f"Installed Valve's installer: {target.relative_to(arguments.root.resolve())}")


if __name__ == "__main__":
    main()
