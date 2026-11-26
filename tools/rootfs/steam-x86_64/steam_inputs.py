#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Pins, package lists and parsers the Steam x86-64 image's input tools share.

`sources.json` is the lock: the Debian snapshot, Valve's client manifest and
runtime, and the digest of the guest graphics source list. `prepare-inputs.py`
fetches what the lock names, `resolve-pins.py` proposes a new lock, and the
tests read both through this module.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import datetime
import hashlib
import json
from pathlib import Path
import re

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2] if len(HERE.parents) > 2 else HERE
LOCK = HERE / "sources.json"
CLIENT_MANIFEST = HERE / "steam-client.manifest"
PACKAGES = HERE / "packages"
GRAPHICS_SOURCES = REPOSITORY / "tools/rootfs/vulkan/sources.tsv"

SNAPSHOT = "https://snapshot.debian.org/archive"
DEBIAN_SUITES = ("trixie", "trixie-updates", "trixie-backports")
SECURITY_SUITES = ("trixie-security",)
COMPONENTS = "main contrib non-free non-free-firmware"
TIMESTAMP = re.compile(r"^[0-9]{8}T[0-9]{6}Z$")
SHA256 = re.compile(r"^[0-9a-f]{64}$")
RUNTIME_VERSION = re.compile(r"^3c\.[0-9]+\.[0-9]{8}\.[0-9]+$")
CLIENT_CDN = "https://client-update.steamstatic.com"
RUNTIME_TARBALL = "steam-runtime-steamrt-amd64.tar.xz"
LOCK_KEYS = (
    "schema", "debian_suite", "debian_architecture", "debian_snapshot",
    "debian_security_snapshot", "steam_channel", "steam_manifest_name",
    "steam_platform", "steam_client_version", "steam_manifest_sha256",
    "steam_runtime_repository", "steam_runtime_snapshot", "steam_runtime_sha256",
    "steam_runtime_size", "guest_graphics_sources_sha256",
)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def read_lock(path: Path = LOCK) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def package_list(name: str, directory: Path = PACKAGES) -> list[str]:
    """The names in packages/NAME.txt, one per line, comments and blanks dropped."""
    names = []
    for line in (directory / f"{name}.txt").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]*", line):
                raise ValueError(f"unsafe package name in {name}.txt: {line!r}")
            names.append(line)
    if len(set(names)) != len(names):
        raise ValueError(f"packages/{name}.txt repeats a package")
    return names


def timestamp_datetime(value: str) -> datetime.datetime:
    if TIMESTAMP.fullmatch(value) is None:
        raise ValueError(f"not a snapshot timestamp: {value!r}")
    return datetime.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=datetime.timezone.utc)


def snapshot_source_lines(lock: dict, *, signed_by: str | None = None) -> list[str]:
    """The apt source lines of the lock's snapshot, one per suite.

    A snapshot's Release files expire, so each line opts out of the validity
    check; the archive key still signs them.
    """
    options = ["check-valid-until=no"]
    if signed_by:
        options.append(f"signed-by={signed_by}")
    prefix = f"deb [{' '.join(options)}] {SNAPSHOT}"
    lines = [f"{prefix}/debian/{lock['debian_snapshot']}/ {suite} {COMPONENTS}"
             for suite in DEBIAN_SUITES]
    lines += [f"{prefix}/debian-security/{lock['debian_security_snapshot']}/ {suite} {COMPONENTS}"
              for suite in SECURITY_SUITES]
    return lines


class ClientManifest:
    """Valve's client manifest: its version, platform and the packages it names."""

    def __init__(self, text: str) -> None:
        platform = re.match(r'\s*"([A-Za-z0-9_]+)"', text)
        version = re.search(r'"version"\s*"(\d+)"', text)
        if not platform or not version:
            raise RuntimeError("not a Steam client manifest")
        self.platform = platform[1]
        self.version = version[1]
        self.packages: list[tuple[str, int, str]] = []
        for _, body in re.findall(r'"([^"\n]+)"\s*\{([^{}]+)\}', text):
            fields = dict(re.findall(r'"([^"\n]+)"\s*"([^"\n]+)"', body))
            if "file" not in fields:
                continue
            name = fields["file"]
            if Path(name).name != name or not re.fullmatch(r"[A-Za-z0-9_.-]+", name):
                raise RuntimeError("unsafe Steam package name")
            if not fields.get("size", "").isdigit() or SHA256.fullmatch(fields.get("sha2", "")) is None:
                raise RuntimeError(f"Steam package {name} lacks a size or a SHA-256")
            self.packages.append((name, int(fields["size"]), fields["sha2"]))
        if not self.packages:
            raise RuntimeError("the Steam client manifest names no packages")

    @property
    def total_bytes(self) -> int:
        return sum(size for _, size, _ in self.packages)


def parse_snapshot_listing(html: str) -> list[str]:
    """Every snapshot timestamp a snapshot.debian.org month listing links."""
    return sorted(set(re.findall(r'href="(?:[^"]*/)?([0-9]{8}T[0-9]{6}Z)/?"', html)))


def newest_before(timestamps: list[str], now: datetime.datetime, minimum_age: datetime.timedelta) -> str | None:
    """The newest timestamp at least `minimum_age` older than `now`, or None."""
    eligible = [stamp for stamp in timestamps if timestamp_datetime(stamp) <= now - minimum_age]
    return max(eligible) if eligible else None


def runtime_directory_version(text: str) -> str | None:
    """The runtime version a `latest-*` directory's VERSION.txt or BUILD_ID.txt names."""
    value = text.strip().splitlines()[0].strip() if text.strip() else ""
    if re.fullmatch(r"[0-9]+\.[0-9]{8}\.[0-9]+", value):
        value = "3c." + value
    return value if RUNTIME_VERSION.fullmatch(value) else None


def sums_entry(text: str, name: str) -> str | None:
    """The SHA-256 a SHA256SUMS file lists for `name`."""
    for line in text.splitlines():
        fields = line.split()
        if len(fields) == 2 and fields[1].lstrip("*") == name and SHA256.fullmatch(fields[0]):
            return fields[0]
    return None
