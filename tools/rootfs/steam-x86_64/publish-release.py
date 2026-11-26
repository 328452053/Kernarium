#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Publish a built Deckarium image as a release directory.

The input is the producer's output directory (`build.sh --output-dir`), which
holds one system image per compression variant and the inventories they share.
The publisher checks that the build ran from the tracked inputs of this commit,
composes `release-manifest.json`, copies the files the manifest declares for the
chosen variant and verifies the result before it publishes the directory with
one rename. Nothing here accepts the release: that is the descriptor's change
(`accept-release.py --print-acceptance`).
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import image_release as release  # noqa: E402
from image_release import fail, release_inputs  # noqa: E402

COMMON_FILES = {
    "inventory/packages.tsv": "common/packages.tsv",
    "inventory/binaries.tsv": "common/binaries.tsv",
    "inventory/licences.tsv": "common/licences.tsv",
    "inventory/provenance.json": "common/provenance.json",
}
# The two files the build host never runs: a change to either needs no new build,
# though it still moves the release's input trees.
PUBLISHER_SIDE = {f"{release.PRODUCER}/publish-release.py", f"{release.PRODUCER}/image_release.py"}


def read_json(path: Path, label: str) -> dict:
    if not path.is_file() or path.is_symlink():
        fail(f"{label} is missing or unsafe: {path}")
    return release.contract_checks.parse_json_object(path.read_bytes(), label, release.error)


def git_blob_sha256(repository: Path, relative: str) -> str:
    try:
        data = release_inputs.git(repository, "show", f"HEAD:{relative}")
    except release_inputs.InputError as failure:
        fail(str(failure))
    return hashlib.sha256(data).hexdigest()


def require_clean_inputs(repository: Path) -> list[str]:
    """The input paths, none of which differs from HEAD in the work tree."""
    try:
        paths = release_inputs.input_paths(repository / release.INPUT_LIST)
        status = release_inputs.git(
            repository, "status", "--porcelain=v1", "-z", "--untracked-files=all",
            "--", *paths, release.INPUT_LIST, release.DISK_POLICY, release.KERNEL_DESCRIPTOR,
        ).decode("utf-8", "replace")
    except release_inputs.InputError as failure:
        fail(str(failure))
    dirty = [entry[3:] for entry in status.split("\0") if len(entry) > 3]
    if dirty:
        fail("the release's inputs have uncommitted changes: " + ", ".join(sorted(dirty)[:10]))
    return paths


def check_provenance(provenance: dict, repository: Path, rows: list[tuple[str, str, str]]) -> None:
    """The build ran from this commit's lock and from the input files this commit has."""
    lock = json.loads((repository / release.LOCK).read_text(encoding="utf-8"))
    for key, value in lock.items():
        if provenance.get(key) != value:
            fail(f"the image was built from another lock: {key} differs from {release.LOCK}")
    sources = provenance.get("producer_sources")
    if not isinstance(sources, dict) or not sources:
        fail("the provenance records no producer sources")
    for path, digest in sorted(sources.items()):
        row = release_inputs.covering_row(rows, path)
        if row is None:
            fail(f"the provenance names a producer source no input row covers: {path}")
        if row[0] != release_inputs.INPUT or path in PUBLISHER_SIDE:
            continue
        if git_blob_sha256(repository, path) != digest:
            fail(f"the image was built from another {path} than this commit has: build it again")
    graphics = provenance.get("vulkan_runtime")
    if not isinstance(graphics, dict) or not isinstance(graphics.get("mesa"), dict):
        fail("the provenance records no guest graphics runtime")
    if not isinstance(provenance.get("vulkan_runtime_receipt_sha256"), str):
        fail("the provenance records no guest graphics receipt")
    carried = provenance.get("steam_installer")
    if not isinstance(carried, dict) or carried.get("member_sha256") != lock["steam_installer_member_sha256"]:
        fail("the image carries another installer than the lock pins")


def check_candidate_sums(candidate: Path) -> None:
    """The producer's own SHA256SUMS agrees with every file it lists, and lists them all."""
    sums = candidate / "SHA256SUMS"
    if not sums.is_file() or sums.is_symlink():
        fail("the candidate has no SHA256SUMS")
    listed: dict[str, str] = {}
    for line in sums.read_text(encoding="utf-8").splitlines():
        digest, _, name = line.partition("  ")
        if len(digest) != 64 or not name.startswith("./"):
            fail(f"the candidate's SHA256SUMS has a malformed line: {line!r}")
        listed[name[2:]] = digest
    actual = sorted(path.relative_to(candidate).as_posix() for path in candidate.rglob("*")
                    if path.is_file() and path.name != "SHA256SUMS")
    if sorted(listed) != actual:
        fail("the candidate's SHA256SUMS does not list exactly the candidate's files")
    for name, digest in sorted(listed.items()):
        if release.sha256_file(candidate / name) != digest:
            fail(f"the candidate's {name} differs from its SHA256SUMS")


def copy_regular(source: Path, destination: Path) -> None:
    if not source.is_file() or source.is_symlink():
        fail(f"a published payload is missing or unsafe: {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination, follow_symlinks=False)
    destination.chmod(0o644)


def file_record(path: Path) -> dict:
    return {"sha256": release.sha256_file(path), "size": path.stat().st_size}


def compose(candidate: Path, variant: str, release_id: str, repository: Path, outer_revision: str,
            provenance: dict, builder: dict, tracked: dict, published_at: str) -> dict:
    level, cluster = release.VARIANTS[variant]
    lock = json.loads((repository / release.LOCK).read_text(encoding="utf-8"))
    graphics = provenance["vulkan_runtime"]["mesa"]
    options = [
        "pinned Debian snapshot",
        "guest graphics runtime built from the pinned sources",
        "Valve's installer in the system image; the client is downloaded onto the data disk",
        f"zstd level {level}, {cluster}-byte clusters",
    ]
    return {
        "schema_version": release.SCHEMA_VERSION,
        "release_id": release_id,
        "directory_name": release.DIRECTORY_PREFIX + release_id,
        "product_family": release.PRODUCT_FAMILY,
        "acceptance": "accepted",
        "published_at_utc": published_at,
        "kernel": {
            "slice": "x86_64", "family": "mainline-6.18", "page_size": 4096, **tracked["kernel"],
        },
        "image": {
            "compression": {"algorithm": "zstd", "level": level, "cluster_bytes": cluster,
                            "variant": variant},
            "data_layout": tracked["image"]["data_layout"],
            "system": file_record(candidate / "variants" / variant / "system.erofs"),
        },
        "installer": {
            "manifest": lock["steam_installer_manifest"],
            "manifest_version": lock["steam_installer_manifest_version"],
            "package": lock["steam_installer_package"],
            "package_sha256": lock["steam_installer_package_sha256"],
            "member": lock["steam_installer_member"],
            "member_size": lock["steam_installer_member_size"],
            "member_sha256": lock["steam_installer_member_sha256"],
        },
        "source": {
            "debian_snapshot": lock["debian_snapshot"],
            "debian_security_snapshot": lock["debian_security_snapshot"],
            "lock_sha256": tracked["source"]["lock_sha256"],
            "guest_graphics": {
                "sources_sha256": lock["guest_graphics_sources_sha256"],
                "mesa_release": graphics["release"],
                "mesa_patched_tree": graphics["patched_tree"],
                "receipt_sha256": provenance["vulkan_runtime_receipt_sha256"],
            },
        },
        "outer": {"revision": outer_revision, "dirty": False, **tracked["outer"]},
        "producer": {
            "entry_point": f"{release.PRODUCER}/build.sh",
            "builder": builder,
            "options": options,
        },
        "inventory": [],
    }


def publish(candidate: Path, variant: str, release_id: str, release_root: Path,
            repository: Path) -> Path:
    if variant not in release.VARIANTS:
        fail(f"unknown compression variant {variant!r}; the variants are {sorted(release.VARIANTS)}")
    if release.RELEASE_ID_RE.fullmatch(release_id) is None:
        fail("release ID must be lowercase letters, digits, dots, dashes and underscores")
    for label, path in (("candidate", candidate), ("release root", release_root)):
        if not path.is_absolute() or any(part in (".", "..") for part in path.parts):
            fail(f"{label} must be a normalized absolute path")
    if not candidate.is_dir() or candidate.is_symlink():
        fail("candidate must be a real directory")
    require_clean_inputs(repository)
    rows = release_inputs.read_rows(repository / release.INPUT_LIST)
    outer_revision = release_inputs.git(repository, "rev-parse", "HEAD").decode().strip()
    tracked = release.tracked_identity(repository)

    check_candidate_sums(candidate)
    provenance = read_json(candidate / "common/provenance.json", "the candidate's provenance")
    builder = read_json(candidate / "common/builder.json", "the candidate's builder record")
    check_provenance(provenance, repository, rows)

    directory_name = release.DIRECTORY_PREFIX + release_id
    destination = release_root / directory_name
    if destination.exists() or destination.is_symlink():
        fail(f"release already exists: {destination}")
    release_root.mkdir(parents=True, exist_ok=True)
    published_at = datetime.datetime.now(datetime.timezone.utc).replace(
        microsecond=0).isoformat().replace("+00:00", "Z")
    manifest = compose(candidate, variant, release_id, repository, outer_revision, provenance,
                       builder, tracked, published_at)
    temporary_parent = Path(tempfile.mkdtemp(prefix=f".{directory_name}.", dir=release_root))
    staging = temporary_parent / directory_name
    staging.mkdir()
    try:
        copy_regular(candidate / "variants" / variant / "system.erofs", staging / "guest/system.erofs")
        copy_regular(repository / release.DISK_POLICY, staging / "guest/disk-policy.json")
        for published, source in COMMON_FILES.items():
            copy_regular(candidate / source, staging / published)
        for relative, (role, file_format) in sorted(release.PAYLOADS.items()):
            manifest["inventory"].append({
                "path": relative, "role": role, "format": file_format,
                "size": (staging / relative).stat().st_size,
            })
        (staging / release.MANIFEST).write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        release.verify_release(staging, repository)
        os.replace(staging, destination)
        temporary_parent.rmdir()
    except BaseException:
        shutil.rmtree(temporary_parent, ignore_errors=True)
        raise
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--candidate", required=True, type=Path,
                        help="the producer's output directory")
    parser.add_argument("--variant", required=True, choices=sorted(release.VARIANTS))
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--release-root", type=Path,
                        help="where the release directory is created "
                             "(default: <repository>/.build/deckarium/candidates)")
    parser.add_argument("--repository", type=Path, default=release.REPOSITORY,
                        help="the Git work tree the image was built from (default: this one)")
    arguments = parser.parse_args(argv)
    repository = arguments.repository.resolve()
    release_root = arguments.release_root or repository / ".build/deckarium/candidates"
    destination = publish(arguments.candidate.resolve(), arguments.variant, arguments.release_id,
                          release_root, repository)
    print(f"published Deckarium image release: {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
