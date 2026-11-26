#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Prepare and verify the Deckarium image's inputs. The producer's network stage.

Everything fetched is named by the lock (`sources.json`): the Debian root and
builder root from a pinned snapshot, Valve's installer package by SHA-256, and
the guest graphics sources by commit. `--verify` reads nothing from the
network and re-hashes every recorded payload.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steam_inputs as lockfile  # noqa: E402

HERE = lockfile.HERE
HOST_TOOLS = ("mmdebstrap", "mkfs.erofs", "unshare", "zstd", "tar", "git", "sudo")
# Components of tools/rootfs/vulkan/sources.tsv that enter the guest runtime.
GRAPHICS_COMPONENTS = ("venus-protocol", "mesa", "vulkan-headers", "vulkan-loader")
GRAPHICS_DIRECTORIES = {
    "mesa": "mesa",
    "venus-protocol": "venus-protocol",
    "vulkan-headers": "Vulkan-Headers",
    "vulkan-loader": "Vulkan-Loader",
}
ROOT_FILES = ("base.tar.zst", "base.packages.tsv", "builder.tar.zst", "builder.packages.tsv")


def sha256(path: Path) -> str:
    return lockfile.sha256_file(path)


def download(url: str, path: Path, expected: str | None = None, *, size: int | None = None,
             fetch: bool = True) -> dict:
    if path.is_symlink():
        raise RuntimeError(f"refusing symlink input: {path}")
    if path.is_file():
        digest = sha256(path)
        if expected and digest != expected:
            raise RuntimeError(f"cached payload checksum differs: {path}")
    else:
        if not fetch:
            raise RuntimeError(f"prepared payload is missing: {path}")
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + ".partial")
        print(f"Downloading {url}", flush=True)
        with urllib.request.urlopen(url, timeout=300) as response, temporary.open("wb") as output:
            shutil.copyfileobj(response, output)
        digest = sha256(temporary)
        if expected and digest != expected:
            raise RuntimeError(f"downloaded checksum differs: {path.name}")
        temporary.rename(path)
    if size is not None and path.stat().st_size != size:
        raise RuntimeError(f"payload size differs from the lock: {path.name}")
    return {"url": url, "file": str(path), "sha256": digest}


def installer_path(root: Path, lock: dict) -> Path:
    return root / "steam-installer" / lock["steam_installer_package"]


def payload_specs(root: Path, lock: dict) -> list[tuple[str, Path, str, int | None]]:
    """(url, file, sha256, size) of every payload Valve serves: the installer package."""
    return [(f"{lockfile.CLIENT_CDN}/{lock['steam_installer_package']}", installer_path(root, lock),
             lock["steam_installer_package_sha256"], lock["steam_installer_package_size"])]


def prune_superseded(root: Path) -> list[str]:
    """Remove what earlier locks left below `root` and this lock no longer names.

    An earlier lock cached Valve's whole client package set and its runtime.
    """
    removed = []
    directory = root / "steam-packages"
    if directory.is_dir() and not directory.is_symlink():
        for path in sorted(directory.iterdir()):
            if path.is_file() and not path.is_symlink():
                path.unlink()
                removed.append(f"steam-packages/{path.name}")
        if not any(directory.iterdir()):
            directory.rmdir()
    runtime = root / "steam-runtime.tar.xz"
    if runtime.is_file() and not runtime.is_symlink():
        runtime.unlink()
        removed.append(runtime.name)
    return removed


def graphics_rows() -> list[dict[str, str]]:
    header, *rows = [line.split("\t") for line in lockfile.GRAPHICS_SOURCES.read_text().splitlines()
                     if line and not line.startswith("#")]
    return [dict(zip(header, row, strict=True)) for row in rows if row[0] in GRAPHICS_COMPONENTS]


def validate_lock(lock: dict) -> str:
    """Check the lock against the tracked files it pins; return the policy digest."""
    if tuple(lock) != lockfile.LOCK_KEYS:
        raise RuntimeError("sources.json keys differ from the lock schema")
    if lock["schema"] != lockfile.LOCK_SCHEMA or lock["debian_architecture"] != "amd64" \
            or lock["debian_suite"] != "trixie":
        raise RuntimeError("sources.json describes another product")
    for key in ("debian_snapshot", "debian_security_snapshot"):
        lockfile.timestamp_datetime(lock[key])
    for key in ("steam_installer_package_sha256", "steam_installer_member_sha256",
                "guest_graphics_sources_sha256"):
        if lockfile.SHA256.fullmatch(lock[key]) is None:
            raise RuntimeError(f"{key} is not a SHA-256")
    if lock["steam_installer_member"] != lockfile.INSTALLER_MEMBER:
        raise RuntimeError("the lock's installer is not Valve's native client binary")
    if lock["steam_installer_manifest"] != f"steam_client_{lockfile.INSTALLER_PLATFORM}":
        raise RuntimeError("the installer comes from a manifest other than the stable native client's")
    if not lock["steam_installer_manifest_version"].isdigit():
        raise RuntimeError("the installer's manifest version is not a number")
    if re.fullmatch(r"steam_steamrt_[a-z0-9]+\.zip\.[0-9a-f]{40}", lock["steam_installer_package"]) is None:
        raise RuntimeError("the installer package name is not a steam_steamrt package of the client CDN")
    for key in ("steam_installer_package_size", "steam_installer_member_size"):
        if not isinstance(lock[key], int) or isinstance(lock[key], bool) or lock[key] <= 0:
            raise RuntimeError(f"{key} is not a positive integer")
    if lockfile.sha256_file(lockfile.GRAPHICS_SOURCES) != lock["guest_graphics_sources_sha256"]:
        raise RuntimeError("guest graphics sources differ from the lock: pin the current list")
    policy = hashlib.sha256()
    names = ["sources.json", "prepare-base.sh",
             *sorted(f"packages/{path.name}" for path in lockfile.PACKAGES.glob("*.txt"))]
    for name in names:
        policy.update(name.encode())
        policy.update(bytes.fromhex(lockfile.sha256_file(HERE / name)))
    return policy.hexdigest()


def verify_installer(root: Path, lock: dict) -> None:
    """The cached installer package holds the one binary the lock pins."""
    lockfile.check_installer_member(lockfile.read_installer_member(installer_path(root, lock)), lock)


def run_git(*arguments: str, cwd: Path | None = None) -> str:
    result = subprocess.run(
        ["git", "-c", "protocol.version=2", *arguments], cwd=cwd, text=True, check=False,
        capture_output=True, stdin=subprocess.DEVNULL,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1",
             "GIT_CONFIG_GLOBAL": os.devnull})
    if result.returncode != 0:
        raise RuntimeError(f"git {arguments[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def fetch_graphics_source(row: dict[str, str], destination: Path) -> dict:
    """A shallow repository holding the pinned release tag's commit, verified by its objects."""
    if not destination.exists():
        partial = destination.with_name(destination.name + ".partial")
        shutil.rmtree(partial, ignore_errors=True)
        partial.parent.mkdir(parents=True, exist_ok=True)
        run_git("init", "--quiet", "--bare", str(partial))
        reference = row["release_ref"]
        print(f"Fetching {row['repository']} {reference}", flush=True)
        run_git("fetch", "--quiet", "--depth=1", row["repository"],
                f"refs/tags/{reference}:refs/tags/{reference}", cwd=partial)
        partial.rename(destination)
    reference = row["release_ref"]
    found = {
        "release_object": run_git("rev-parse", f"refs/tags/{reference}", cwd=destination),
        "commit": run_git("rev-parse", f"refs/tags/{reference}^{{commit}}", cwd=destination),
    }
    found["tree"] = run_git("rev-parse", f"{found['commit']}^{{tree}}", cwd=destination)
    if (found["release_object"], found["commit"], found["tree"]) != (
            row["release_object"], row["base_commit"], row["base_tree"]):
        raise RuntimeError(f"{row['component']} is not the pinned source: {found}")
    return {"component": row["component"], "directory": str(destination), **found}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--verify", action="store_true")
    parser.add_argument("--no-fetch", action="store_true")
    parser.add_argument("--validate-lock-only", action="store_true")
    args = parser.parse_args()
    lock = lockfile.read_lock()
    policy = validate_lock(lock)
    if args.validate_lock_only:
        print("Steam x86-64 source lock is valid")
        return
    root = args.root.resolve()
    receipt = root / "inputs.json"
    if args.verify or args.no_fetch:
        recorded = json.loads(receipt.read_text())
        if any(recorded.get(key) != value for key, value in lock.items()):
            raise RuntimeError("prepared input identities differ from the current lock")
        if recorded.get("policy_sha256") != policy:
            raise RuntimeError("prepared input policy differs; run preparation with the current lock")
        recorded_digests = {entry["file"]: entry["sha256"] for entry in recorded["payloads"]}
        for _, path, digest, _ in payload_specs(root, lock):
            if recorded_digests.get(str(path)) != digest:
                raise RuntimeError(f"prepared payload receipt differs from the lock: {path.name}")
        for name in ROOT_FILES:
            if str(root / name) not in recorded_digests:
                raise RuntimeError(f"prepared payload receipt is missing: {name}")
        for entry in recorded["payloads"]:
            path = Path(entry["file"])
            if not path.is_relative_to(root):
                raise RuntimeError("prepared payload is outside the input root")
            download(entry["url"], path, entry["sha256"], fetch=False)
        verify_installer(root, lock)
        for row in graphics_rows():
            fetch_graphics_source(row, root / "graphics-sources" / GRAPHICS_DIRECTORIES[row["component"]])
        print(f"Verified Steam x86-64 build inputs: {root}")
        return
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        raise RuntimeError("Steam x86-64 preparation requires native x86-64 Linux")
    missing = [tool for tool in HOST_TOOLS if shutil.which(tool) is None]
    if missing:
        raise RuntimeError(f"the build host lacks: {', '.join(missing)}")
    root.mkdir(parents=True, exist_ok=True)
    recorded = dict(lock)
    recorded["policy_sha256"] = policy
    recorded["payloads"] = [download(url, path, digest, size=size)
                            for url, path, digest, size in payload_specs(root, lock)]
    verify_installer(root, lock)
    for name in prune_superseded(root):
        print(f"Removed superseded Steam input {name}", flush=True)
    recorded["graphics_sources"] = [
        fetch_graphics_source(row, root / "graphics-sources" / GRAPHICS_DIRECTORIES[row["component"]])
        for row in graphics_rows()]
    # The snapshot's source lines and the package lists are the base script's inputs.
    (root / "debian-sources.list").write_text("\n".join(lockfile.snapshot_source_lines(lock)) + "\n")
    for name in ("base", "builder", "backports"):
        (root / f"{name}.list").write_text("\n".join(lockfile.package_list(name)) + "\n")
    subprocess.run(["bash", str(HERE / "prepare-base.sh"), str(root), policy], check=True)
    for name in ROOT_FILES:
        recorded["payloads"].append(download("prepared:debian-trixie-amd64", root / name))
    receipt.write_text(json.dumps(recorded, indent=2) + "\n")
    print(f"Prepared Steam x86-64 build inputs: {root}")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"prepare-inputs.py: {error}", file=sys.stderr)
        raise SystemExit(1)
