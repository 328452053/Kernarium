#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""List the licences of an image's installed packages, from their copyright files."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
from pathlib import Path
import re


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


def inventory(root: Path, client_version: str) -> list[tuple[str, str, str]]:
    rows = []
    for package, version in installed_packages(root):
        path = root / "usr/share/doc" / package / "copyright"
        text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        rows.append((package, version, ";".join(licence_names(text)) or "unknown"))
    rows.append(("deckarium-image-files", "-", "GPL-2.0-or-later"))
    rows.append(("steam-client-seed", client_version, "proprietary"))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--client-version", required=True)
    parser.add_argument("--output", required=True, type=Path)
    options = parser.parse_args()
    rows = inventory(options.root, options.client_version)
    options.output.write_text("package\tversion\tlicences\n" + "".join("\t".join(row) + "\n" for row in rows))
    print(f"Listed the licences of {len(rows)} entries")


if __name__ == "__main__":
    main()
