# SPDX-License-Identifier: GPL-2.0-or-later
"""Synthetic signing bindings for the transport fixtures."""

import hashlib
from contextlib import nullcontext


def setup(H, K, root, seed):
    tools = root / "fixture-tools"
    H.D1(tools)
    H.D2(
        tools / "sign_release.py",
        b"""import hashlib

PLATFORM_KEYS=("releasekey","platform","media","shared")

def check_private_directory(keys):
    assert keys.is_dir()

def key_arguments(target,keys):
    assert target.read_bytes()

def pem_digest(certificate):
    return hashlib.sha256(certificate).hexdigest()
""",
    )
    entries = K.dummy(seed)
    for role, fixture in zip(K.ROLES[1:], ("fixture00", "fixture01", "fixture02"), strict=True):
        for suffix in (".pk8", ".x509.pem"):
            entries[role + suffix] = entries.pop(fixture + suffix)
    source = root / "keys/lineage-24"
    H.D1(source)
    for name, (link, value) in entries.items():
        path = source / name
        if link:
            path.symlink_to(value)
        else:
            H.D2(path, value)
    inventory = root / "certificate-inventory"
    approved = "".join(
        f"{role} {hashlib.sha256(entries[role + '.x509.pem'][1]).hexdigest()}\n" for role in K.ROLES
    )
    H.D2(inventory, approved.encode())
    return source, inventory, tools


def pin(transport, tools):
    transport.check_producer = lambda: None
    transport.producer_tools = lambda _run: nullcontext(tools)
