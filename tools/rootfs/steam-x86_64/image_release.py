#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The Deckarium image release: its manifest, descriptor and verifier.

A release is a directory: `release-manifest.json` and the files it declares,
the system image, the seed image, the disk policy and the inventories. The
accepted descriptor (`metadata/accepted-release.env`) names the one release a
build of the application may carry, by the digests of its two images and the
Git object IDs of the paths that decide them. Publishing, accepting, staging and
the archive check all read a release through this module.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys

HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2] if len(HERE.parents) > 2 else HERE
for _tools in ("kernel/common/artifacts", "android/lineage-24/tools"):
    if str(REPOSITORY / _tools) not in sys.path:
        sys.path.insert(0, str(REPOSITORY / _tools))
import android_image  # noqa: E402
import contract_checks  # noqa: E402
import release_inputs  # noqa: E402

_CHECKS = contract_checks.ContractChecks("Deckarium image release")
error = _CHECKS.error
fail = _CHECKS.fail
require_exact_keys = _CHECKS.require_exact_keys
require_string = _CHECKS.require_string
require_integer = _CHECKS.require_integer
require_hex = _CHECKS.require_hex
safe_relative = _CHECKS.safe_relative
parse_assignments = contract_checks.parse_assignments

PRODUCER = "tools/rootfs/steam-x86_64"
METADATA = f"{PRODUCER}/metadata"
DESCRIPTOR = f"{METADATA}/accepted-release.env"
INPUT_LIST = f"{METADATA}/input-paths.tsv"
DISK_POLICY = f"{METADATA}/disk-policy.json"
LOCK = f"{PRODUCER}/sources.json"
KERNEL_DESCRIPTOR = "kernel/mainline-6.18/slices/x86_64/artifacts/accepted-4k.env"
SCHEMA_VERSION = 1
PRODUCT_FAMILY = "deckarium-debian13-x86_64-4k"
DIRECTORY_PREFIX = "deckarium-debian13-x86_64-4k-"
MANIFEST = "release-manifest.json"
RELEASE_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
MAX_MANIFEST = 1 << 20
VARIANTS = {
    "zstd3-1m": (3, 1 << 20),
    "zstd15-64k": (15, 1 << 16),
    "zstd15-16k": (15, 1 << 14),
}
LABELS = {"guest/system.erofs": "uml-steam-x86", "guest/seed.erofs": "uml-steam-seed"}
PAYLOADS = {
    "guest/system.erofs": ("system-image", "erofs"),
    "guest/seed.erofs": ("seed-image", "erofs"),
    "guest/disk-policy.json": ("disk-policy", "json"),
    "inventory/packages.tsv": ("package-inventory", "tsv"),
    "inventory/binaries.tsv": ("binary-inventory", "tsv"),
    "inventory/licences.tsv": ("licence-inventory", "tsv"),
    "inventory/provenance.json": ("provenance", "json"),
}
IMAGES = ("guest/system.erofs", "guest/seed.erofs")
# What an application carries of a release: the manifest, both images, the disk
# policy the host reads, and the licence inventory its acknowledgements list.
STAGED_FILES = (MANIFEST, *IMAGES, "guest/disk-policy.json", "inventory/licences.tsv")
STABLE_CHANNEL = "stable"

TOP_LEVEL_KEYS = {
    "schema_version", "release_id", "directory_name", "product_family", "acceptance",
    "published_at_utc", "kernel", "image", "seed", "source", "outer", "producer", "inventory",
}
KERNEL_KEYS = {"slice", "family", "release_id", "release", "page_size", "abi_version",
               "abi_fingerprint", "final_tree"}
IMAGE_KEYS = {"compression", "home_mode", "data_layout", "system", "seed"}
COMPRESSION_KEYS = {"algorithm", "level", "cluster_bytes", "variant"}
FILE_KEYS = {"sha256", "size"}
SEED_KEYS = {"client_version", "channel", "manifest_sha256", "runtime_snapshot", "runtime_sha256"}
SOURCE_KEYS = {"debian_snapshot", "debian_security_snapshot", "lock_sha256", "guest_graphics"}
GRAPHICS_KEYS = {"sources_sha256", "mesa_release", "mesa_patched_tree", "receipt_sha256"}
OUTER_KEYS = {"revision", "dirty", "input_trees"}
PRODUCER_KEYS = {"entry_point", "builder", "options"}
BUILDER_KEYS = {"os", "architecture", "mkfs_erofs", "mmdebstrap"}
INVENTORY_KEYS = {"path", "role", "format", "size"}

PREFIX = "DECKARIUM_IMAGE_ACCEPTED_"
ACCEPTANCE_FIELDS = (
    ("SCHEMA", True), ("RELEASE_ID", False), ("DIRECTORY_NAME", False), ("PRODUCT_FAMILY", False),
    ("SYSTEM_SHA256", False), ("SEED_SHA256", False), ("DATA_LAYOUT", True),
    ("KERNEL_RELEASE_ID", False), ("KERNEL_FINAL_TREE", False), ("OUTER_REVISION", False),
    ("PAGE_SIZE", True), ("INPUT_TREES", False),
)
ACCEPTANCE_KEYS = {PREFIX + key for key, _ in ACCEPTANCE_FIELDS}


def sha256_file(path: Path) -> str:
    return contract_checks.sha256_path(path)


def channel_name(lock: dict) -> str:
    """The Steam client channel a lock names; the plain channel has no name of its own."""
    return lock["steam_channel"] or STABLE_CHANNEL


def read_manifest_bytes(path: Path) -> bytes:
    if not path.is_file() or path.is_symlink():
        fail(f"{path.name} is missing or unsafe")
    data = path.read_bytes()
    if len(data) > MAX_MANIFEST:
        fail(f"{path.name} is larger than {MAX_MANIFEST} bytes")
    return data


def load_manifest(release_root: Path) -> dict:
    data = read_manifest_bytes(release_root / MANIFEST)
    return validate_manifest(contract_checks.parse_json_object(data, "the release manifest", error))


def file_record(value: object, label: str) -> None:
    record = require_exact_keys(value, FILE_KEYS, label)
    require_hex(record["sha256"], 64, f"{label} SHA-256")
    require_integer(record["size"], f"{label} size", minimum=1)


def validate_manifest(value: object) -> dict:
    manifest = require_exact_keys(value, TOP_LEVEL_KEYS, "release manifest")
    if manifest["schema_version"] != SCHEMA_VERSION or isinstance(manifest["schema_version"], bool):
        fail("release manifest schema version is unsupported")
    release_id = require_string(manifest["release_id"], "release ID")
    if RELEASE_ID_RE.fullmatch(release_id) is None:
        fail("release ID has an unsafe format")
    if manifest["directory_name"] != DIRECTORY_PREFIX + release_id:
        fail("release directory name does not match the release ID")
    if manifest["product_family"] != PRODUCT_FAMILY:
        fail("release product family is not the Deckarium Debian 13 x86-64 4 KiB image")
    if manifest["acceptance"] != "accepted":
        fail("release is not marked accepted")
    require_string(manifest["published_at_utc"], "publication timestamp")

    kernel = require_exact_keys(manifest["kernel"], KERNEL_KEYS, "kernel")
    if kernel["slice"] != "x86_64" or kernel["family"] != "mainline-6.18":
        fail("kernel is not the mainline-6.18 x86_64 slice")
    for key in ("release_id", "release"):
        require_string(kernel[key], f"kernel.{key}")
    require_hex(kernel["final_tree"], 40, "kernel final tree")
    if require_integer(kernel["page_size"], "kernel page size") != 4096:
        fail("kernel page size is not 4096")
    require_integer(kernel["abi_version"], "kernel ABI version", minimum=1)
    if re.fullmatch(r"0x[0-9a-f]{16}", require_string(kernel["abi_fingerprint"], "ABI fingerprint")) is None:
        fail("kernel ABI fingerprint has an unsafe format")

    image = require_exact_keys(manifest["image"], IMAGE_KEYS, "image")
    compression = require_exact_keys(image["compression"], COMPRESSION_KEYS, "image.compression")
    variant = compression["variant"]
    if variant not in VARIANTS or compression["algorithm"] != "zstd":
        fail("image compression is not one of the produced variants")
    if (compression["level"], compression["cluster_bytes"]) != VARIANTS[variant]:
        fail("image compression parameters differ from the variant's")
    if image["home_mode"] not in ("overlay", "copy"):
        fail("image home mode is neither overlay nor copy")
    require_integer(image["data_layout"], "data layout", minimum=1)
    file_record(image["system"], "image.system")
    file_record(image["seed"], "image.seed")

    seed = require_exact_keys(manifest["seed"], SEED_KEYS, "seed")
    for key in ("client_version", "channel", "runtime_snapshot"):
        require_string(seed[key], f"seed.{key}")
    for key in ("manifest_sha256", "runtime_sha256"):
        require_hex(seed[key], 64, f"seed.{key}")

    source = require_exact_keys(manifest["source"], SOURCE_KEYS, "source")
    for key in ("debian_snapshot", "debian_security_snapshot"):
        if re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", require_string(source[key], f"source.{key}")) is None:
            fail(f"source.{key} is not a snapshot timestamp")
    require_hex(source["lock_sha256"], 64, "source lock SHA-256")
    graphics = require_exact_keys(source["guest_graphics"], GRAPHICS_KEYS, "source.guest_graphics")
    require_hex(graphics["sources_sha256"], 64, "graphics sources SHA-256")
    require_hex(graphics["receipt_sha256"], 64, "graphics receipt SHA-256")
    require_hex(graphics["mesa_patched_tree"], 40, "Mesa patched tree")
    require_string(graphics["mesa_release"], "Mesa release")

    outer = require_exact_keys(manifest["outer"], OUTER_KEYS, "outer")
    require_hex(outer["revision"], 40, "outer revision")
    if outer["dirty"] is not False:
        fail("accepted release records a dirty outer project")
    validate_input_trees(outer["input_trees"])

    producer = require_exact_keys(manifest["producer"], PRODUCER_KEYS, "producer")
    if producer["entry_point"] != f"{PRODUCER}/build.sh":
        fail("release records an unexpected producer entry point")
    builder = require_exact_keys(producer["builder"], BUILDER_KEYS, "producer.builder")
    for key in BUILDER_KEYS:
        text = require_string(builder[key], f"producer.builder.{key}")
        if re.search(r"(^|[ (])/[^ )]+", text):
            fail(f"producer.builder.{key} stores an absolute filesystem path")
    if builder["architecture"] != "x86_64":
        fail("release was not produced on an x86_64 builder")
    options = producer["options"]
    if not isinstance(options, list) or not all(isinstance(option, str) and option for option in options):
        fail("producer options must be a list of strings")

    inventory = manifest["inventory"]
    if not isinstance(inventory, list):
        fail("release inventory must be an array")
    seen: list[str] = []
    for index, raw in enumerate(inventory):
        entry = require_exact_keys(raw, INVENTORY_KEYS, f"inventory entry {index}")
        path = safe_relative(entry["path"], f"inventory entry {index} path")
        if path not in PAYLOADS:
            fail(f"undeclared release payload: {path}")
        if (entry["role"], entry["format"]) != PAYLOADS[path]:
            fail(f"inventory role or format differs for {path}")
        require_integer(entry["size"], f"inventory size for {path}", minimum=1)
        seen.append(path)
    if seen != sorted(PAYLOADS):
        fail("release inventory differs from its fixed contract")
    return manifest


def validate_input_trees(trees: object) -> None:
    if not isinstance(trees, dict) or not trees:
        fail("outer.input_trees must be a nonempty object")
    for path, object_id in trees.items():
        if (not isinstance(path, str) or not release_inputs.normalized(path)
                or not isinstance(object_id, str) or release_inputs.OBJECT_ID_RE.fullmatch(object_id) is None):
            fail(f"outer.input_trees has a malformed entry: {path!r}")


# ------------------------------------------------------------ tracked tree --


def tracked_identity(repository: Path) -> dict[str, dict]:
    """The manifest fields the tracked tree determines (the publisher adds the rest)."""
    try:
        trees = release_inputs.object_ids(
            repository, release_inputs.input_paths(repository / INPUT_LIST))
    except release_inputs.InputError as failure:
        fail(f"cannot record the release input trees: {failure}")
    policy = json.loads((repository / DISK_POLICY).read_text(encoding="utf-8"))
    kernel = parse_assignments(repository / KERNEL_DESCRIPTOR, error)
    return {
        "image": {"data_layout": policy["data_layout"]},
        "source": {"lock_sha256": sha256_file(repository / LOCK)},
        "kernel": {
            "release_id": kernel["UML_KERNEL_ARTIFACT_RELEASE_ID"],
            "release": kernel["UML_KERNEL_ARTIFACT_RELEASE"],
            "final_tree": kernel["UML_KERNEL_ARTIFACT_FINAL_TREE"],
            "abi_version": int(kernel["UML_KERNEL_ARTIFACT_ABI_VERSION"]),
            "abi_fingerprint": kernel["UML_KERNEL_ARTIFACT_ABI_FINGERPRINT"],
        },
        "outer": {"input_trees": trees},
    }


def verify_tracked_identity(manifest: dict, repository: Path) -> None:
    for section, expected in tracked_identity(repository).items():
        for key, value in expected.items():
            if manifest[section][key] != value:
                fail(f"release {section} identity differs from tracked {key}")


# -------------------------------------------------------------- acceptance --


def acceptance_values(manifest: dict) -> dict[str, str]:
    return {PREFIX + key: value for key, value in {
        "SCHEMA": str(manifest["schema_version"]),
        "RELEASE_ID": manifest["release_id"],
        "DIRECTORY_NAME": manifest["directory_name"],
        "PRODUCT_FAMILY": manifest["product_family"],
        "SYSTEM_SHA256": manifest["image"]["system"]["sha256"],
        "SEED_SHA256": manifest["image"]["seed"]["sha256"],
        "DATA_LAYOUT": str(manifest["image"]["data_layout"]),
        "KERNEL_RELEASE_ID": manifest["kernel"]["release_id"],
        "KERNEL_FINAL_TREE": manifest["kernel"]["final_tree"],
        "OUTER_REVISION": manifest["outer"]["revision"],
        "PAGE_SIZE": str(manifest["kernel"]["page_size"]),
        "INPUT_TREES": release_inputs.render_trees(manifest["outer"]["input_trees"]),
    }.items()}


def render_acceptance(manifest: dict) -> str:
    """The accepted-release.env text that selects a release."""
    values = acceptance_values(manifest)
    lines = ["# SPDX-License-Identifier: GPL-2.0-or-later",
             "# Reviewed static Deckarium Debian 13 x86-64 4 KiB image release identity."]
    for key, numeric in ACCEPTANCE_FIELDS:
        value = values[PREFIX + key]
        lines.append(f"{PREFIX}{key}={value}" if numeric else f"{PREFIX}{key}='{value}'")
    return "\n".join(lines) + "\n"


def render_no_release() -> str:
    """The descriptor of a tree that has accepted no image release."""
    return ("# SPDX-License-Identifier: GPL-2.0-or-later\n"
            "# No Deckarium image release is accepted yet. `accept-release.py --print-acceptance`\n"
            "# prints the text that replaces this file once the owner accepts a release.\n"
            f"{PREFIX}SCHEMA={SCHEMA_VERSION}\n"
            f"{PREFIX}RELEASE_ID=''\n")


def read_acceptance(path: Path) -> dict[str, str] | None:
    """The descriptor's values, or None when it records that nothing is accepted."""
    values = parse_assignments(path, error)
    if values.get(PREFIX + "SCHEMA") != str(SCHEMA_VERSION):
        fail("accepted descriptor has an unsupported schema")
    if values.get(PREFIX + "RELEASE_ID") == "":
        if set(values) != {PREFIX + "SCHEMA", PREFIX + "RELEASE_ID"}:
            fail("accepted descriptor names no release but carries other fields")
        return None
    if set(values) != ACCEPTANCE_KEYS:
        fail("accepted descriptor keys differ from the fixed contract")
    return values


def verify_acceptance(manifest: dict, descriptor: dict[str, str]) -> None:
    for key, value in acceptance_values(manifest).items():
        if descriptor.get(key) != value:
            fail(f"release differs from accepted descriptor field {key}")


# ---------------------------------------------------------------- the files --


def verify_inventory(release_root: Path, manifest: dict) -> None:
    expected_files = set(PAYLOADS) | {MANIFEST}
    expected_dirs = {"."} | {str(parent) for relative in expected_files
                             for parent in PurePosixPath(relative).parents if str(parent) != "."}
    actual_files: set[str] = set()
    actual_dirs: set[str] = {"."}
    for root, directories, files in os.walk(release_root, topdown=True, followlinks=False):
        base = Path(root).relative_to(release_root)
        for name in directories:
            if not stat.S_ISDIR((Path(root) / name).lstat().st_mode):
                fail(f"unsafe release directory: {(base / name).as_posix()}")
            actual_dirs.add((base / name).as_posix())
        for name in files:
            if not stat.S_ISREG((Path(root) / name).lstat().st_mode):
                fail(f"unsafe release payload: {(base / name).as_posix()}")
            actual_files.add((base / name).as_posix())
    if actual_files != expected_files:
        fail("release file set differs from its manifest "
             f"(missing={sorted(expected_files - actual_files)}, extra={sorted(actual_files - expected_files)})")
    if actual_dirs != expected_dirs:
        fail("release directory set differs from its manifest")
    for entry in manifest["inventory"]:
        if (release_root / entry["path"]).stat().st_size != entry["size"]:
            fail(f"release payload size differs for {entry['path']}")


def check_image(release_root: Path, manifest: dict, relative: str, label: str) -> None:
    record = manifest["image"]["system" if relative == IMAGES[0] else "seed"]
    path = release_root / relative
    if path.stat().st_size != record["size"] or sha256_file(path) != record["sha256"]:
        fail(f"{label} does not match the digest in the manifest")
    with path.open("rb") as stream:
        prefix = stream.read(1152)
    superblock = android_image.erofs_superblock(prefix, label, error)
    if superblock.block_size_bits != 12:
        fail(f"{label} is not on 4 KiB blocks")
    if not superblock.compression_algorithms & (1 << android_image.EROFS_ALGORITHM_ZSTD):
        fail(f"{label} is not compressed with zstd")
    found = prefix[1024 + 64:1024 + 80].split(b"\0", 1)[0].decode("ascii", "replace")
    if found != LABELS[relative]:
        fail(f"{label} carries the volume label {found!r}, not {LABELS[relative]!r}")


def verify_semantics(release_root: Path, manifest: dict) -> None:
    for relative, label in (("guest/system.erofs", "the system image"), ("guest/seed.erofs", "the seed image")):
        check_image(release_root, manifest, relative, label)
    policy = json.loads((release_root / "guest/disk-policy.json").read_text(encoding="utf-8"))
    if policy.get("data_layout") != manifest["image"]["data_layout"]:
        fail("the disk policy's data layout differs from the manifest's")
    provenance = json.loads((release_root / "inventory/provenance.json").read_text(encoding="utf-8"))
    seeded = provenance.get("steam_seed", {})
    if not all(isinstance(seeded.get(key), str) for key in ("client", "webhelper", "installed_manifest")):
        fail("the provenance does not record the seeded client")
    if provenance.get("steam_client_version") != manifest["seed"]["client_version"]:
        fail("the provenance names another client version than the manifest")
    if provenance.get("home_mode") != manifest["image"]["home_mode"]:
        fail("the provenance names another home mode than the manifest")


def verify_release(release_root: Path, repository: Path, *, descriptor: Path | None = None,
                   semantic: bool = True) -> dict:
    """Check a release against the tracked tree, or against an accepted descriptor."""
    if not release_root.is_absolute():
        fail("release source must be an absolute local path")
    if not release_root.is_dir() or release_root.is_symlink():
        fail("release source must be a regular local directory")
    manifest = load_manifest(release_root)
    if release_root.name != manifest["directory_name"]:
        fail("release directory basename differs from its manifest")
    if descriptor is None:
        verify_tracked_identity(manifest, repository)
    else:
        values = read_acceptance(descriptor)
        if values is None:
            fail("no release is accepted: the descriptor names none")
        verify_acceptance(manifest, values)
    verify_inventory(release_root, manifest)
    if semantic:
        verify_semantics(release_root, manifest)
    return manifest


def verify_staged(staged: Path, release_root: Path | None = None) -> dict:
    """Check what an application carries of a release: the files, the manifest and the images.

    With the release the files were copied from, every staged file is also that
    release's own, byte for byte.
    """
    for directory in (staged, staged / "guest", staged / "inventory"):
        if directory.is_symlink() or not directory.is_dir():
            fail(f"the staged system has no real directory {directory.relative_to(staged) or '.'}")
    found = sorted(path.relative_to(staged).as_posix() for path in staged.rglob("*"))
    wanted = sorted({*STAGED_FILES, "guest", "inventory"})
    if found != wanted:
        fail(f"the staged system's files differ from {sorted(STAGED_FILES)}: {found}")
    for relative in STAGED_FILES:
        if not (staged / relative).is_file() or (staged / relative).is_symlink():
            fail(f"the staged {relative} is not a regular file")
    manifest = load_manifest(staged)
    sizes = {entry["path"]: entry["size"] for entry in manifest["inventory"]}
    for relative in STAGED_FILES[1:]:
        if (staged / relative).stat().st_size != sizes[relative]:
            fail(f"the staged {relative} differs in size from the manifest's")
    for relative, label in zip(IMAGES, ("the system image", "the seed image")):
        check_image(staged, manifest, relative, label)
    if release_root is not None:
        for relative in STAGED_FILES:
            if (staged / relative).read_bytes() != (release_root / relative).read_bytes():
                fail(f"the staged {relative} is not the release's")
    return manifest
