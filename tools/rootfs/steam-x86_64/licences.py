#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Measure the installed package notices and the directly integrated graphics notices."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
from pathlib import Path
import re


# The paths name notices in the source trees that stage-runtime.py has just
# verified against the pinned revisions. The markers identify their terms.
GRAPHICS = (
    ("mesa", "mesa-venus", "mesa/docs/license.rst", "MIT", "MIT license"),
    ("vulkan_loader", "vulkan-loader", "Vulkan-Loader/LICENSE.txt", "Apache-2.0", "Apache 2.0 License"),
)
RUNTIME = "usr/share/uml-vulkan/guest-runtime.json"


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def add_graphics_notices(receipt: Path, sources: Path) -> None:
    runtime = json.loads(receipt.read_text())
    for key, name, relative, identifier, marker in GRAPHICS:
        path = sources / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{name}: missing source notice {relative}")
        data = path.read_bytes()
        notice = data.decode("utf-8")
        if marker not in notice:
            raise ValueError(f"{name}: source notice does not identify {identifier}")
        runtime[key]["licence"] = {"identifier": identifier, "text": notice, "sha256": digest(data)}
    # The receipt's original writer makes it read-only. Replace it once all
    # records have been measured, before publishing the graphics runtime.
    staged = receipt.with_suffix(".new")
    with staged.open("x", encoding="utf-8") as output:
        json.dump(runtime, output, indent=2, sort_keys=True)
        output.write("\n")
    staged.chmod(0o444)
    staged.replace(receipt)


def graphics_rows(runtime: dict) -> list[tuple[str, str, str, str]]:
    rows = []
    for key, name, _, identifier, marker in GRAPHICS:
        component = runtime.get(key, {})
        version = component.get("release")
        record = component.get("licence")
        if (not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9._+\-]+", version)
                or version == "-" or not isinstance(record, dict) or record.get("identifier") != identifier
                or not isinstance(record.get("text"), str) or marker not in record["text"]
                or record.get("sha256") != digest(record["text"].encode("utf-8"))):
            raise ValueError(f"{name}: missing or invalid licence record")
        rows.append((name, version, identifier, record["sha256"]))
    return rows


def installed_packages(root: Path) -> list[tuple[str, str]]:
    """(package, version) of every package dpkg's status file marks installed."""
    packages = []
    for paragraph in (root / "var/lib/dpkg/status").read_text(encoding="utf-8", errors="replace").split("\n\n"):
        fields = dict(re.findall(r"^([A-Za-z-]+): (.*)$", paragraph, re.M))
        if fields.get("Status", "").endswith(" installed") and "Package" in fields:
            packages.append((fields["Package"], fields.get("Version", "")))
    return sorted(packages)


def licence_names(copyright_text: str) -> list[str]:
    """The short licence names a machine-readable copyright file declares."""
    names: set[str] = set()
    for value in re.findall(r"^License: *(.+)$", copyright_text, re.M):
        for name in re.split(r"\s+(?:or|and)\s+|,\s*", value.strip()):
            if re.fullmatch(r"[A-Za-z0-9.+_-]+", name):
                names.add(name)
    return sorted(names)


def inventory(root: Path, installer_version: str) -> list[tuple[str, str, str, str]]:
    rows = []
    for package, version in installed_packages(root):
        path = root / "usr/share/doc" / package / "copyright"
        data = path.read_bytes() if path.is_file() else b""
        names = licence_names(data.decode("utf-8", errors="replace"))
        rows.append((package, version, ";".join(names) or "unknown", digest(data) if data else "-"))
    rows.extend(graphics_rows(json.loads((root / RUNTIME).read_text())))
    notice = (root / "usr/share/doc/deckarium-image/copyright").read_bytes()
    if not notice.strip():
        raise ValueError("deckarium-image-files: empty notice")
    for name in ("deckarium-image-files", "kernarium-screen", "uml-va-v4l2"):
        rows.append((name, "-", "GPL-2.0-or-later", digest(notice)))
    relay_notice = (root / "usr/share/doc/kernarium-gamepad/copyright").read_bytes()
    if not relay_notice.strip():
        raise ValueError("kernarium-gamepad: empty notice")
    rows.append(("kernarium-gamepad", "-", "Apache-2.0", digest(relay_notice)))
    # Valve's installer is the only proprietary file; the client it downloads is not in the image.
    rows.append(("steam-client-installer", installer_version, "proprietary", "-"))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--measure-graphics", nargs=2, type=Path, metavar=("RECEIPT", "SOURCES"),
                        help="add the checked graphics source notices to a new runtime receipt")
    parser.add_argument("--root", type=Path)
    parser.add_argument("--installer-version",
                        help="the version of the client manifest that named the installer")
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if options.measure_graphics:
        try:
            add_graphics_notices(*options.measure_graphics)
        except (OSError, ValueError, KeyError) as error:
            parser.exit(1, f"licences.py: {error}\n")
        return
    if options.root is None or options.installer_version is None or options.output is None:
        parser.error("--root, --installer-version and --output are required")
    try:
        rows = inventory(options.root, options.installer_version)
        options.output.write_text("package\tversion\tlicences\tnotice_sha256\n"
                                  + "".join("\t".join(row) + "\n" for row in rows))
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"licences.py: {error}\n")
    print(f"Listed the licences of {len(rows)} entries")


if __name__ == "__main__":
    main()
