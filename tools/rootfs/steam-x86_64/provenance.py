#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Record every build-side input as the build consumed it, and the identity of what the image carries."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def blob_entry(path: Path) -> str:
    """`git ls-tree`'s "MODE BLOB-ID" for a file or link of the build tree."""
    if path.is_symlink():
        mode, data = "120000", os.readlink(path).encode()
    else:
        mode, data = ("100755" if path.stat().st_mode & 0o111 else "100644"), path.read_bytes()
    return f"{mode} {hashlib.sha1(b'blob %d' % len(data) + b'\0' + data, usedforsecurity=False).hexdigest()}"


def consumed_inputs(repository: Path, listed: Path) -> dict[str, str]:
    """Every file below an `input` row of the tracked input list, as it is in this build tree.

    The publisher compares this set, its members and their identities, with the
    commit's own, so a file added, removed or changed after the build is a stale candidate.
    """
    paths = [line.split("\t")[1] for line in listed.read_text().splitlines()
             if line and not line.startswith("#") and line.split("\t")[0] == "input"]
    found: dict[str, str] = {}
    for relative in sorted(paths):
        base = repository / relative
        if base.is_symlink() or base.is_file():
            found[relative] = blob_entry(base)
        elif base.is_dir():
            for directory, directories, names in os.walk(base):
                directories[:] = sorted(name for name in directories if name != "__pycache__")
                for name in (*sorted(names), *(name for name in directories if (Path(directory) / name).is_symlink())):
                    path = Path(directory) / name
                    found[path.relative_to(repository).as_posix()] = blob_entry(path)
        else:
            raise SystemExit(f"provenance.py: an input path is missing from the build tree: {relative}")
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path, help="the system image's tree")
    parser.add_argument("--graphics-receipt", type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    repository = here.parents[2]
    recorded = json.loads((args.inputs / "inputs.json").read_text())
    # The directories of the host that fetched the inputs say nothing about the
    # image: a payload keeps its file name and a graphics source its component.
    for payload in recorded.get("payloads", []):
        payload["file"] = Path(payload["file"]).name
    for source in recorded.get("graphics_sources", []):
        source.pop("directory", None)
    recorded["build_inputs"] = consumed_inputs(repository, here / "metadata/input-paths.tsv")
    # The maintained Vulkan guest publishes the installed runtime's identity
    # here, and the image carries no other record of which one it ships.
    graphics = args.root / "usr/share/uml-vulkan/guest-runtime.json"
    if graphics.is_file():
        recorded["vulkan_runtime"] = json.loads(graphics.read_text())
    if args.graphics_receipt is not None:
        recorded["vulkan_runtime_receipt_sha256"] = digest(args.graphics_receipt)
    # What the image carries of Valve's, read from the tree rather than the lock.
    recorded["steam_installer"] = {"member_sha256": digest(args.root / "usr/share/uml-steam/installer" / recorded["steam_installer_member"])}
    args.output.write_text(json.dumps(recorded, indent=2) + "\n")


if __name__ == "__main__":
    main()
