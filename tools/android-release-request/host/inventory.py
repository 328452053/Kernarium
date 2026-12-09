# SPDX-License-Identifier: GPL-2.0-or-later
"""Authenticate the r37 system range and export its public identity sets."""

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from signing_identities import require, scan_tree

SHA = re.compile(r"[0-9a-f]{64}")
RECEIPT_ROLES = {"releasekey", "platform", "media", "shared"}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked_json(path, expected):
    require(isinstance(expected, str) and SHA.fullmatch(expected), "invalid SHA-256 pin")
    data = path.read_bytes()
    require(digest(data) == expected, f"{path.name} differs from its accepted digest")
    value = json.loads(data)
    require(isinstance(value, dict), f"invalid {path.name}")
    return value


def pins(descriptor, artifact, release, release_id):
    def field(name):
        rows = [line for line in descriptor.splitlines() if line.startswith(name + "=")]
        require(len(rows) == 1, f"missing or repeated {name}")
        value = re.fullmatch("[A-Z0-9_]+='([^']+)'", rows[0])
        require(value, f"invalid {name}")
        return value[1]

    require(field("LINEAGE24_ACCEPTED_AOT_RELEASE_ID") == release_id, "unexpected AOT release ID")
    description = checked_json(
        artifact / "artifact.json", field("LINEAGE24_ACCEPTED_AOT_ARTIFACT_SHA256")
    )
    bound = description["release"]
    manifest_hash = bound["release_manifest_sha256"]
    system_hash = bound["system_partition_sha256"]
    require(
        bound["release_id"] == release_id and SHA.fullmatch(system_hash),
        "invalid AOT release binding",
    )
    manifest = checked_json(release / "release-manifest.json", manifest_hash)
    require(manifest["release_id"] == release_id, "unexpected release manifest ID")
    layout = next(
        (item for item in manifest["inventory"] if item["path"] == "guest/partition-layout.json"),
        {},
    )
    layout_hash = layout.get("sha256")
    require(layout_hash is None or SHA.fullmatch(layout_hash), "invalid layout pin")
    return (release_id, manifest_hash, system_hash, layout_hash or "-")


def copy_partition(release, system_hash, layout_hash, target):
    from android_image import MAX_LAYOUT, partition_range_in

    with (release / "guest/partition-layout.json").open("rb") as stream:
        layout = stream.read(MAX_LAYOUT + 1)
    if layout_hash != "-":
        require(digest(layout) == layout_hash, "partition layout SHA-256 differs")
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with (
        os.fdopen(os.open(release / "guest/system.img", flags), "rb") as disk,
        target.open("xb") as output,
    ):
        info = os.fstat(disk.fileno())
        require(stat.S_ISREG(info.st_mode), "system.img is not regular")
        start, capacity = partition_range_in(layout, info.st_size, "system", ValueError)
        entries = json.loads(layout)["system_disk"]["partitions"]
        remaining = next(
            item.get("image_bytes") for item in entries if item.get("name") == "system"
        )
        require(
            type(remaining) is int and 0 < remaining <= capacity,
            "invalid system partition image size",
        )
        disk.seek(start)
        check = hashlib.sha256()
        while remaining:
            block = disk.read(min(remaining, 8 << 20))
            require(block, "short system.img read")
            check.update(block)
            output.write(block)
            remaining -= len(block)
    require(check.hexdigest() == system_hash, "system partition SHA-256 differs")


def cross_check(receipt, certs):
    seen = set()
    prefix = "signing_certificate_sha256_"
    for row in receipt.splitlines():
        if not row.startswith(prefix):
            continue
        field, sep, value = row.partition("\t")
        role = field.removeprefix(prefix)
        require(sep and role in RECEIPT_ROLES - seen, "invalid receipt signing identity row")
        require(value in certs, f"receipt certificate absent from authenticated image: {role}")
        seen.add(role)
    require(seen == RECEIPT_ROLES, "incomplete receipt signing identities")


def format_inventory(certs, payloads):
    return "".join(
        f"{kind} {value}\n"
        for kind, values in (("cert", certs), ("payload", payloads))
        for value in sorted(values)
    )


def parse_inventory(raw):
    require(raw and raw.endswith("\n") and len(raw) <= 256 << 10, "invalid signing inventory")
    found = {"cert": set(), "payload": set()}
    for row in raw.splitlines():
        match = re.fullmatch(r"(cert|payload) ([0-9a-f]{64})", row)
        require(match and match[2] not in found[match[1]], "invalid signing inventory row")
        found[match[1]].add(match[2])
    require(all(found.values()), "incomplete signing inventory")
    return found


def remote_inventory(work, release, release_id, manifest_hash, system_hash, layout_hash):
    from extract_image import unpack

    fsck = shutil.which("fsck.erofs")
    require(fsck, "fsck.erofs unavailable")
    result = subprocess.run(
        [fsck, "--version"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=10,
        check=True,
        text=True,
    )
    versions = re.findall(r"^available decompressors:\s*(.*)$", result.stdout, re.M)
    require(
        len(versions) == 1 and "zstd" in [name.strip() for name in versions[0].split(",")],
        "fsck.erofs lacks zstd decompression",
    )
    manifest = checked_json(release / "release-manifest.json", manifest_hash)
    require(
        manifest["release_id"] == release_id and SHA.fullmatch(system_hash),
        "wrong baseline release",
    )
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="r38-inventory-", dir=work) as scratch:
        root = Path(scratch)
        image = root / "system.erofs"
        copy_partition(release, system_hash, layout_hash, image)
        # The private file starts at the verified partition offset, so fsck reads it at offset zero.
        unpack(Path(fsck), image, root / "system")
        certs, payloads, count = scan_tree(root / "system")
        cross_check((release / "provenance/build-receipt.tsv").read_text(), certs)
    return f"archives {count}\n" + format_inventory(certs, payloads)


def remote_program(modules, source):
    """Keep the verified extractor, metadata reader and this command in one SSH process."""
    return (
        "import signal, sys, types\n"
        f"for name, source in {list(modules.items())!r}:\n"
        "    module = types.ModuleType(name)\n"
        "    module.__file__ = '/sealed/modules/' + name + '.py'\n"
        "    sys.modules[name] = module\n"
        "    exec(compile(source, module.__file__, 'exec'), module.__dict__)\n"
        f"exec(compile({source!r}, '<sealed inventory>', 'exec'))\n"
    ).encode()


def interrupted(signum, _frame):
    raise SystemExit(128 + signum)


if __name__ == "__main__":
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupted)
    work, release, *pins_on_mac = sys.argv[1:]
    try:
        sys.stdout.write(remote_inventory(Path(work), Path(release), *pins_on_mac))
    except ValueError as error:
        # The relative archive path and failing construct are useful to the operator.
        message = str(error).replace("\n", " ")
        sys.stdout.write("inventory-refused " + message[:512] + "\n")
        raise SystemExit(69) from None
