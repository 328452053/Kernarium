# SPDX-License-Identifier: GPL-2.0-or-later
"""Deterministic in-memory ustar and the sealed names/types manifest."""

import hashlib
import importlib.util
import io
import os
import random
import re
import stat
import sys
import tarfile
from pathlib import Path


def records(path):
    root = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY)
    try:
        info = os.fstat(root)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("key source permissions")
        result = {}
        for name in sorted(os.listdir(root)):
            info = os.stat(name, dir_fd=root, follow_symlinks=False)
            if stat.S_ISLNK(info.st_mode):
                result[name] = (True, os.readlink(name, dir_fd=root))
            elif stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077:
                with os.fdopen(
                    os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root), "rb"
                ) as f:
                    result[name] = (False, f.read(1 << 20))
            else:
                raise ValueError("invalid key member metadata")
        return result
    finally:
        os.close(root)


ROLES = ("releasekey", "platform", "media", "shared")


def private_inventory(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise ValueError("signing inventory must be an owner-only regular file")
        data = stream.read(1025).decode("ascii")
    found = {}
    for row in data.splitlines():
        match = re.fullmatch(r"([a-z]+) ([0-9a-f]{64})", row)
        if not match or match[1] in found:
            raise ValueError("invalid signing certificate inventory")
        found[match[1]] = match[2]
    if len(data) > 1024 or not data.endswith("\n") or found.keys() != set(ROLES):
        raise ValueError("incomplete signing certificate inventory")
    return found


def receipt_inventory(path):
    rows = path.read_text(encoding="utf-8").splitlines()
    if not rows or rows[0] != "key\tvalue":
        raise ValueError("expected an accepted release provenance receipt")
    prefix = "signing_certificate_sha256_"
    found = {}
    for row in rows[1:]:
        if row.startswith(prefix):
            match = re.fullmatch(prefix + r"([a-z]+)\t([0-9a-f]{64})", row)
            if not match or match[1] in found:
                raise ValueError("invalid release certificate provenance")
            found[match[1]] = match[2]
    if found.keys() != set(ROLES):
        raise ValueError("incomplete release certificate provenance")
    return "".join(f"{role} {found[role]}\n" for role in ROLES)


def bound_archive(tools, metadata, source, inventory):
    approved = private_inventory(inventory)
    spec = importlib.util.spec_from_file_location("sign_release", tools / "sign_release.py")
    signer = importlib.util.module_from_spec(spec)
    import_paths = sys.path[:]
    sys.path.insert(0, str(tools))
    try:
        spec.loader.exec_module(signer)
        if signer.PLATFORM_KEYS != ROLES:
            raise ValueError("signing roles differ from the frozen producer")
        signer.check_private_directory(source)
        signer.key_arguments(metadata, source)
        members = records(source)
        for role in ROLES:
            link, certificate = members[f"{role}.x509.pem"]
            if link or signer.pem_digest(certificate) != approved[role]:
                raise ValueError("bound signing certificate differs from the approved inventory")
        return archive(members)
    finally:
        sys.path[:] = import_paths


def dummy(seed):
    generator = random.Random(seed)
    result = {
        f"{name}.{extension}": (False, generator.randbytes(size))
        for name in ["releasekey", *[f"fixture{i:02d}" for i in range(66)]]
        for extension, size in (("pk8", 1217), ("x509.pem", 1675))
    }
    for ext in ("pk8", "x509.pem"):
        result["testkey." + ext] = (True, "releasekey." + ext)
    return result


def archive(members):
    if sum(link for link, _ in members.values()) != 2 or len(members) != 136:
        raise ValueError("key member count")
    for name, (link, value) in members.items():
        if (
            not re.fullmatch(r"[A-Za-z0-9_.-]+", name)
            or name in (".", "..")
            or (link and (value not in members or members[value][0]))
        ):
            raise ValueError("key member or link shape")
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as bundle:
        for name, (link, value) in sorted(members.items()):
            member = tarfile.TarInfo(name)
            member.mode = 0o600
            if link:
                member.type = tarfile.SYMTYPE
                member.linkname = value
                bundle.addfile(member)
            else:
                member.size = len(value)
                bundle.addfile(member, io.BytesIO(value))
    head = "".join(
        f"{'l' if link else 'f'} {name}\n" for name, (link, _) in sorted(members.items())
    ).encode()
    return out.getvalue(), head + b"self=" + hashlib.sha256(head).hexdigest().encode() + b"\n"


if __name__ == "__main__":
    mode, *args = sys.argv[1:]
    if mode == "--inventory-from-receipt" and len(args) == 1:
        print(receipt_inventory(Path(args[0])), end="")
        sys.exit(0)
    data, manifest = archive(dummy(args[0] if args else "dry"))
    if mode == "--check-only":
        if len(data) != 317440:
            raise SystemExit("dummy archive shape")
        print("PASS dummy key archive 134+2 members, 317440 bytes")
    elif mode in ("--dummy", "--manifest"):
        sys.stdout.buffer.write(manifest if mode == "--manifest" else data)
    else:
        raise SystemExit(64)
