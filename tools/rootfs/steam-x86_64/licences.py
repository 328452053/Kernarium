#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Inventory the installed Deckarium notices and verify the graphics notice inputs."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
from collections import deque
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tarfile

import steam_inputs


# (receipt section, source pin, display name, source directory, notice path, identifier)
GRAPHICS = (
    ("mesa", "mesa", "mesa-venus", "mesa", "docs/license.rst", "MIT"),
    ("vulkan_loader", "vulkan-loader", "vulkan-loader", "Vulkan-Loader", "LICENSE.txt", "Apache-2.0"),
)
RUNTIME = "usr/share/uml-vulkan/guest-runtime.json"
IMAGE_NOTICE = "usr/share/doc/deckarium-image/copyright"
RELAY_NOTICE = "usr/share/doc/kernarium-gamepad/copyright"
# Program outputs also use this list in the image audit.
LOCAL_COMPONENTS = {
    "deckarium-image-files": (None, IMAGE_NOTICE, "GPL-2.0-or-later"),
    "kernarium-screen": ("usr/local/libexec/kernarium-screen", IMAGE_NOTICE, "GPL-2.0-or-later"),
    "uml-va-v4l2": ("usr/lib/x86_64-linux-gnu/dri/uml_drv_video.so", IMAGE_NOTICE, "GPL-2.0-or-later"),
    "kernarium-gamepad": ("usr/local/libexec/kernarium-gamepad", RELAY_NOTICE, "Apache-2.0"),
}
PACKAGE_HEADER = "package\tversion\tarchitecture"
LICENCE_HEADER = PACKAGE_HEADER + "\tlicences\tnotice_sha256"
COPYRIGHTS = "inventory/copyrights.tar.gz"
DEP5 = re.compile(r"https?://(?:www\.)?debian\.org/doc/packaging-manuals/copyright-format/1\.0/?")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def notice_record(data: bytes, identifier: str) -> dict[str, str]:
    if not data.strip():
        raise ValueError(f"empty {identifier} notice")
    return {"identifier": identifier, "text": data.decode("utf-8"), "sha256": digest(data)}


def add_graphics_notices(receipt: Path, sources: Path) -> None:
    runtime = json.loads(receipt.read_text())
    for key, _, name, directory, relative, identifier in GRAPHICS:
        path = sources / directory / relative
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"{name}: missing source notice {relative}")
        runtime[key]["licence"] = notice_record(path.read_bytes(), identifier)
    staged = receipt.with_suffix(".new")
    with staged.open("x", encoding="utf-8") as output:
        json.dump(runtime, output, indent=2, sort_keys=True)
        output.write("\n")
    staged.chmod(0o444)
    staged.replace(receipt)


def graphics_rows(runtime: dict, pins: dict | None = None) -> list[tuple[str, str, str, str, bytes]]:
    pins = steam_inputs.graphics_rows() if pins is None else pins
    rows = []
    for key, pin, name, _, _, identifier in GRAPHICS:
        component = runtime.get(key, {})
        version = pins[pin]["release_ref"]
        record = component.get("licence")
        if component.get("release_ref") != version or component.get("release") != version:
            raise ValueError(f"{name}: version differs from the pinned release")
        if not isinstance(record, dict) or not isinstance(record.get("text"), str):
            raise ValueError(f"{name}: missing or invalid licence record")
        data = record["text"].encode("utf-8")
        if record != notice_record(data, identifier):
            raise ValueError(f"{name}: missing or invalid licence record")
        rows.append((name, version, "-", identifier, data))
    return rows


def verify_graphics_notices(receipt: Path, sources: Path) -> None:
    runtime = json.loads(receipt.read_text())
    pins = steam_inputs.graphics_rows()
    rows = graphics_rows(runtime, pins)
    for (_, pin, name, directory, relative, _), (_, _, _, _, notice) in zip(GRAPHICS, rows, strict=True):
        repository = (sources / directory).resolve(strict=True)
        # The prepared repository has already been checked against the lock.
        # Read from its pinned Git object, independent of the supplied receipt
        # and of the checkout. Deckarium's current series leaves these notices
        # intact. A change to a notice requires updating this contract.
        result = subprocess.run(
            ["git", "--no-replace-objects", "-c", f"safe.directory={repository}", "-C", str(repository),
             "show", f"{pins[pin]['base_commit']}:{relative}"],
            check=True, stdout=subprocess.PIPE, timeout=20,
            env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})
        if result.stdout != notice:
            raise ValueError(f"{name}: notice differs from the pinned source")


def installed_packages(root: Path) -> set[tuple[str, str, str]]:
    packages = set()
    for paragraph in (root / "var/lib/dpkg/status").read_text(encoding="utf-8").split("\n\n"):
        fields = dict(re.findall(r"^([A-Za-z-]+): (.*)$", paragraph, re.M))
        if fields.get("Status", "").endswith(" installed"):
            package = (fields["Package"], fields["Version"], fields["Architecture"])
            if package in packages:
                raise ValueError(f"duplicate installed package: {package}")
            packages.add(package)
    return packages


def licence_names(data: bytes) -> str:
    """Use declared short names from DEP-5, with no inference from prose."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return ""
    paragraphs = re.split(r"\n[ \t]*\n", text)
    format_field = re.search(r"^Format:[ \t]*(\S+)[ \t]*$", paragraphs[0], re.M)
    if not format_field or not DEP5.fullmatch(format_field[1]):
        return ""
    names = set()
    for paragraph in paragraphs:
        for name in re.findall(r"^License:[ \t]*([^\n]+)$", paragraph, re.M):
            if name.strip():
                names.add(" ".join(name.split()))
    return "; ".join(sorted(names))


def read_tsv(path: Path, header: str, width: int) -> list[tuple[str, ...]]:
    first, *lines = path.read_text(encoding="utf-8").splitlines()
    if first != header:
        raise ValueError(f"wrong header in {path.name}")
    rows = [tuple(line.split("\t")) for line in lines]
    if any(len(row) != width or any(not cell for cell in row[:3]) for row in rows):
        raise ValueError(f"malformed rows in {path.name}")
    return rows


def package_notice(root: Path, package: str) -> bytes:
    # Resolve Debian's shared documentation links inside the image, including
    # absolute links, without following them into the build host.
    parts = deque(("usr", "share", "doc", package, "copyright"))
    path = root
    links = 0
    while parts:
        part = parts.popleft()
        if part == "..":
            if path == root:
                raise ValueError(f"{package}: copyright link leaves the image")
            path = path.parent
        elif part not in (".", ""):
            path = path / part
            if path.is_symlink():
                links += 1
                if links > 40:
                    raise ValueError(f"{package}: copyright link loop")
                target = PurePosixPath(os.readlink(path))
                path = root if target.is_absolute() else path.parent
                parts.extendleft(reversed(target.parts[1:] if target.is_absolute() else target.parts))
    if not path.is_file():
        raise ValueError(f"{package}: no copyright file")
    data = path.read_bytes()
    if not data.strip():
        raise ValueError(f"{package}: empty copyright file")
    return data


def inventory(root: Path, packages_path: Path, installer_version: str) -> tuple[list[tuple[str, ...]], dict[str, bytes]]:
    packages = read_tsv(packages_path, PACKAGE_HEADER, 3)
    if len(set(packages)) != len(packages) or set(packages) != installed_packages(root):
        raise ValueError("package inventory differs from the installed dpkg status")
    rows = []
    notices = {}

    def append(name: str, version: str, architecture: str, terms: str, data: bytes) -> None:
        checksum = digest(data)
        notices[checksum] = data
        rows.append((name, version, architecture, terms, checksum))

    for package, version, architecture in packages:
        if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", package):
            raise ValueError(f"invalid dpkg package name: {package!r}")
        data = package_notice(root, package)
        append(package, version, architecture, licence_names(data), data)
    for row in graphics_rows(json.loads((root / RUNTIME).read_text())):
        append(*row)
    for name, (_, relative, identifier) in LOCAL_COMPONENTS.items():
        path = root / relative
        if path.is_symlink() or not path.is_file() or not (data := path.read_bytes()).strip():
            raise ValueError(f"{name}: missing installed notice")
        append(name, "-", "-", identifier, data)
    # Valve's installer has an explicit proprietary record and no shipped notice.
    rows.append(("steam-client-installer", installer_version, "-", "proprietary", "-"))
    return rows, notices


def write_inventory(output: Path, archive: Path, rows: list[tuple[str, ...]], notices: dict[str, bytes]) -> None:
    output.write_text(LICENCE_HEADER + "\n" + "".join("\t".join(row) + "\n" for row in rows),
                      encoding="utf-8")
    with tarfile.open(archive, "w:gz", compresslevel=9) as tar:
        for checksum, data in sorted(notices.items()):
            member = tarfile.TarInfo(checksum)
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))


def verify_inventory(packages: Path, licences: Path, archive: Path) -> None:
    expected = read_tsv(packages, PACKAGE_HEADER, 3)
    rows = read_tsv(licences, LICENCE_HEADER, 5)
    installed = [row[:3] for row in rows if row[2] != "-"]
    if expected != installed or len(set(expected)) != len(expected):
        raise ValueError("licence rows differ from the package inventory")
    direct = {name for name, _, arch, _, _ in rows if arch == "-"}
    expected_direct = {*LOCAL_COMPONENTS, *(name for _, _, name, *_ in GRAPHICS), "steam-client-installer"}
    if direct != expected_direct or len(rows) != len(installed) + len(direct):
        raise ValueError("licence inventory has missing or duplicate directly installed components")
    needed = {}
    for name, _, arch, terms, checksum in rows:
        if name == "steam-client-installer" and arch == "-" and terms == "proprietary" and checksum == "-":
            continue
        if not re.fullmatch(r"[0-9a-f]{64}", checksum):
            raise ValueError(f"{name}: invalid notice digest")
        if arch != "-":
            needed.setdefault(checksum, set()).add(terms)
        else:
            needed.setdefault(checksum, set())
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if not member.isfile() or member.name not in needed:
                raise ValueError("copyright archive has an unexpected or duplicate member")
            with tar.extractfile(member) as stream:
                data = stream.read()
            if not data.strip() or digest(data) != member.name:
                raise ValueError("copyright archive has an invalid notice")
            terms = needed.pop(member.name)
            if terms and terms != {licence_names(data)}:
                raise ValueError("package licence terms differ from the notice")
    if needed:
        raise ValueError("copyright archive is missing a notice")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    stages = parser.add_mutually_exclusive_group()
    stages.add_argument("--measure-graphics", nargs=2, type=Path, metavar=("RECEIPT", "SOURCES"))
    stages.add_argument("--verify-graphics", nargs=2, type=Path, metavar=("RECEIPT", "SOURCES"))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--packages", type=Path)
    parser.add_argument("--installer-version")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--copyrights", type=Path)
    options = parser.parse_args()
    try:
        if options.measure_graphics:
            add_graphics_notices(*options.measure_graphics)
        elif options.verify_graphics:
            verify_graphics_notices(*options.verify_graphics)
            print("Graphics notices match the pinned sources")
        else:
            if None in (options.root, options.packages, options.installer_version, options.output, options.copyrights):
                parser.error("--root, --packages, --installer-version, --output and --copyrights are required")
            rows, notices = inventory(options.root, options.packages, options.installer_version)
            write_inventory(options.output, options.copyrights, rows, notices)
            verify_inventory(options.packages, options.output, options.copyrights)
            package_rows = [row for row in rows if row[2] != "-"]
            print(f"Package licence names: {sum(bool(row[3]) for row in package_rows)}/{len(package_rows)}")
            print(f"Copyright archive: {options.copyrights.stat().st_size} bytes ({len(notices)} notices)")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        parser.exit(1, f"licences.py: {error}\n")


if __name__ == "__main__":
    main()
