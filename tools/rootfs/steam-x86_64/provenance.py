#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Record the actual producer sources and the identity of what the image carries."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
from pathlib import Path


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", required=True, type=Path)
    parser.add_argument("--root", required=True, type=Path, help="the system image's tree")
    parser.add_argument("--seed", required=True, type=Path, help="the seed image's tree")
    parser.add_argument("--graphics-receipt", type=Path)
    parser.add_argument("--home-mode", required=True, choices=("overlay", "copy"))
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
    sources = sorted(path for path in here.rglob("*")
                     if path.is_file() and path.name != "README.md"
                     and "__pycache__" not in path.parts)
    # build.sh and the sealing helpers source what every rootfs producer shares.
    sources.append(here.parent / "producer.sh")
    recorded["producer_sources"] = {path.relative_to(repository).as_posix(): digest(path)
                                    for path in sources}
    # The maintained Vulkan guest publishes the installed runtime's identity
    # here, and the image carries no other record of which one it ships.
    graphics = args.root / "usr/share/uml-vulkan/guest-runtime.json"
    if graphics.is_file():
        recorded["vulkan_runtime"] = json.loads(graphics.read_text())
    if args.graphics_receipt is not None:
        recorded["vulkan_runtime_receipt_sha256"] = digest(args.graphics_receipt)
    recorded["home_mode"] = args.home_mode
    recorded["steam_seed"] = {
        "client": digest(args.seed / "steamrt64/steam"),
        "webhelper": digest(args.seed / "steamrt64/steamwebhelper"),
        "installed_manifest": digest(
            args.seed / "package" / f"{recorded['steam_manifest_name']}.manifest"),
    }
    args.output.write_text(json.dumps(recorded, indent=2) + "\n")


if __name__ == "__main__":
    main()
