#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Audit the Deckarium image: the system tree holds no file of Valve's, the seed tree holds the native client."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import zlib


HERE = Path(__file__).resolve().parent
# Valve ships 32-bit compatibility assets inside the client. They are retained
# only under these bundled paths of the seed; the system itself has no i386
# multiarch and no 32-bit loader, so nothing outside them may be I386.
STEAM_BUNDLED_I386 = tuple(name + "/" for name in (
    "linux32", "steamrt32", "steamrt64", "ubuntu12_32", "ubuntu12_64", "legacycompat",
    "steam-runtime-steamrt-amd64",
))
ELF_MACHINES = {3: "I386", 62: "AMD64", 183: "AArch64"}
REQUIRED_ELF = (
    "usr/local/libexec/kernarium-screen",
    "usr/bin/lsof",
    "usr/games/gamescope",
    "usr/games/gamescopereaper",
)
REQUIRED_SEED_ELF = (
    "steamrt64/steam",
    "steamrt64/steamwebhelper",
)
REQUIRED_LIBRARIES = (
    "usr/lib/x86_64-linux-gnu/libcairo.so.2",
    "usr/lib/x86_64-linux-gnu/libX11.so.6",
    "usr/lib/x86_64-linux-gnu/libdrm.so.2",
    "usr/lib/x86_64-linux-gnu/libgtk-x11-2.0.so.0",
    "usr/lib/x86_64-linux-gnu/libopenal.so.1",
    "usr/lib/x86_64-linux-gnu/libnm.so.0",
    # The image's own VA-API backend over the Virtio video decoder.
    "usr/lib/x86_64-linux-gnu/dri/uml_drv_video.so",
)
# Names only Valve's client carries. The system image holds none of them: its
# release is accepted and redistributed apart from the seed's.
VALVE_NAMES = frozenset({
    "steamwebhelper", "steamclient.so", "libcef.so", "steam.sh", "steamrt64", "steamrt32",
    "ubuntu12_32", "ubuntu12_64", "steam-runtime-steamrt-amd64",
})
# Valve's packages link these web-helper files into steamrt64 from ubuntu12_64.
# Without them the native client's helper cannot start and the client reports
# that it needs to be online to update.
SEED_REACHABLE = ("steamrt64/libcef.so", "steamrt64/icudtl.dat", "steamrt64/resources.pak")
USER_VAR = ("log", "cache", "tmp", "spool", "lib/systemd", "lib/private", "lib/dbus", "lib/polkit-1")
HOME_MODES = ("overlay", "copy")


def walk_elf(root: Path, label: str, bundled_i386: tuple[str, ...] = ()) -> dict[str, str]:
    observed = {}
    for directory, _, names in os.walk(root, followlinks=False):
        for name in names:
            path = Path(directory) / name
            if not stat.S_ISREG(path.lstat().st_mode):
                continue
            relative = path.relative_to(root).as_posix()
            if "\n" in relative or "\t" in relative:
                raise RuntimeError(f"binary path is not TSV-safe: {relative!r}")
            with path.open("rb") as stream:
                header = stream.read(20)
            if not header.startswith(b"\x7fELF"):
                continue
            machine = int.from_bytes(header[18:20], "little")
            if len(header) != 20 or header[5] != 1 or machine not in ELF_MACHINES:
                raise RuntimeError(f"invalid ELF payload: {relative}")
            if machine == 183:
                raise RuntimeError(f"unexpected foreign ELF payload: {relative}")
            if machine == 3 and not relative.startswith(bundled_i386):
                raise RuntimeError(f"unexpected system i386 ELF payload: {relative}")
            observed[relative] = ELF_MACHINES[machine]
    return observed


def check_seed(seed: Path) -> None:
    """The seed is laid out as Valve's updater leaves it, not as a raw unzip would."""
    root = seed.resolve()
    for directory, directories, names in os.walk(seed, followlinks=False):
        for name in (*directories, *names):
            if "\\" in name:
                raise RuntimeError(f"the seed keeps a zip path separator in a name: {name!r}")
    for relative in SEED_REACHABLE:
        resolved = (seed / relative).resolve()
        if not resolved.is_file() or not resolved.is_relative_to(root):
            raise RuntimeError(f"the seed's web helper cannot reach {relative}")
    check_installed(seed)


def check_installed(seed: Path) -> None:
    """The seed's list of installed files matches the tree, so Valve's updater downloads nothing."""
    manifests = sorted((seed / "package").glob("steam_client_*.manifest"))
    if len(manifests) != 1:
        raise RuntimeError("the seed carries no single pinned client manifest")
    listing = manifests[0].with_suffix(".installed")
    if not listing.is_file():
        raise RuntimeError("the seed lacks the updater's list of installed files")
    text = listing.read_text()
    body, _, digest = text.rpartition("SHA1=")
    if digest != hashlib.sha1(body.encode()).hexdigest().upper() + "\n":
        raise RuntimeError("the list of installed files fails its own digest")
    *rows, osver, version = body.splitlines()
    if (osver, version) != ("OSVER=-184", "VERSION=3"):
        raise RuntimeError("the list of installed files has an unknown format")
    paths = [row.rpartition(",")[0] for row in rows]
    if paths != sorted(paths, key=lambda path: path.upper()):
        raise RuntimeError("the list of installed files is out of order")
    for row in rows:
        path, _, rest = row.rpartition(",")
        size, _, crc = (int(field) for field in rest.split(";"))
        target = seed / path.rstrip("/")
        if size == -1:
            ok = target.is_dir() and not target.is_symlink()
        elif size == -2:
            ok = target.is_symlink() and zlib.crc32(os.readlink(target).encode()) == crc
        else:
            ok = target.is_file() and not target.is_symlink() and target.stat().st_size == size
            if ok:
                checksum = 0
                with target.open("rb") as stream:
                    while chunk := stream.read(1 << 20):
                        checksum = zlib.crc32(chunk, checksum)
                ok = checksum == crc
        if not ok:
            raise RuntimeError(f"the seed differs from its list of installed files: {path}")


def valve_files(root: Path) -> list[str]:
    found = []
    for directory, directories, names in os.walk(root, followlinks=False):
        for name in (*directories, *names):
            if name in VALVE_NAMES:
                found.append((Path(directory) / name).relative_to(root).as_posix())
    return sorted(found)


def check_contract(root: Path) -> None:
    """What the image's init, session and shutdown rely on is there."""
    rules = root / "etc/udev/rules.d/70-uml-steam-input.rules"
    if not rules.is_file() or not all(word in rules.read_text() for word in ("uinput", "hidraw")):
        raise RuntimeError("the udev rules for Steam's controllers are absent or incomplete")
    tablet = root / "etc/udev/rules.d/70-uml-vnc-tablet.rules"
    if not tablet.is_file() or not all(
            word in tablet.read_text() for word in ("Darwin UML VNC Tablet", 'ENV{ID_INPUT_TOUCHSCREEN}="1"')):
        raise RuntimeError("the udev rule that makes the host's pointer a touchscreen is absent or incomplete")
    unit = root / "etc/systemd/system/steam-shutdown.service"
    script = root / "usr/local/libexec/steam-shutdown"
    if (not unit.is_file() or "ExecStop=/usr/local/libexec/steam-shutdown" not in unit.read_text()
            or not script.is_file() or not os.access(script, os.X_OK)
            or "steam -shutdown" not in script.read_text()):
        raise RuntimeError("the shutdown unit does not ask Steam to exit")
    for line in (HERE / "enabled-units.txt").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            if not list((root / "etc/systemd/system").glob(f"*.wants/{line.strip()}")):
                raise RuntimeError(f"the image does not enable {line.strip()}")
    layout = (root / "usr/share/uml-steam/data-layout").read_text().strip()
    policy = json.loads((HERE / "metadata/disk-policy.json").read_text())
    if layout != str(policy["data_layout"]):
        raise RuntimeError("the image's data layout is not the disk policy's")
    storage = (root / "usr/local/libexec/kernarium-storage.py").read_text()
    if f"DATA_LAYOUT = {layout}\n" not in storage:
        raise RuntimeError("the storage stage does not manage the image's data layout")
    if (root / "usr/share/uml-steam/home-mode").read_text().strip() not in HOME_MODES:
        raise RuntimeError("the image names no known home mode")
    mount = root / "usr/share/uml-steam/seed"
    if not mount.is_dir() or any(mount.iterdir()):
        raise RuntimeError("the seed's mount point is absent or not empty")
    for name in USER_VAR:
        if not (root / "var" / name).is_dir():
            raise RuntimeError(f"the data disk's /var/{name} has no mount point in the image")
    if not (root / "usr/share/uml-steam/home-skel/uml/.steam/steam").is_symlink():
        raise RuntimeError("the home skeleton lacks Steam's links")
    if (root / "var/lib/dpkg").is_symlink():
        raise RuntimeError("the package database must stay in the image's own /var")


def inventory(root: Path, seed: Path) -> list[tuple[str, str, str]]:
    """Audit the system tree and the seed tree; return the rows of the binary inventory."""
    entries = []
    observed = walk_elf(root, "system")
    entries.extend((relative, "ELF", machine) for relative, machine in observed.items())
    check_seed(seed)
    seeded = walk_elf(seed, "seed", STEAM_BUNDLED_I386)
    entries.extend((f"seed:{relative}", "ELF", machine) for relative, machine in seeded.items())
    leaked = valve_files(root)
    if leaked:
        raise RuntimeError(f"the system image holds files of Valve's: {leaked[:5]}")
    for relative in REQUIRED_SEED_ELF:
        if seeded.get(relative) != "AMD64":
            raise RuntimeError(f"required native Steam client is absent or foreign: {relative}")
    for relative in REQUIRED_ELF:
        if observed.get(relative) != "AMD64":
            raise RuntimeError(f"required native Linux executable is absent or foreign: {relative}")
    for relative in REQUIRED_LIBRARIES:
        resolved = (root / relative).resolve()
        if not resolved.is_relative_to(root.resolve()) or observed.get(
                resolved.relative_to(root.resolve()).as_posix()) != "AMD64":
            raise RuntimeError(f"required native Linux library is absent or foreign: {relative}")
    check_contract(root)
    launcher = root / "usr/local/bin/steam"
    if not launcher.is_file() or "steamrt64/steam" not in launcher.read_text():
        raise RuntimeError("the image launcher does not start the native steamrt client")
    if (root / "opt").exists() and any((root / "opt").iterdir()):
        raise RuntimeError("the image bundles no compatibility tool")
    decoder_rule = root / "etc/udev/rules.d/70-uml-virtio-video.rules"
    if not decoder_rule.is_file() or 'SYMLINK+="video-dec%n"' not in decoder_rule.read_text():
        raise RuntimeError("V4L2 decoder discovery rule is absent or invalid")
    session = (root / "usr/local/bin/steam-gaming-session").read_text()
    if "LIBVA_DRIVER_NAME=uml" not in session or "KERNARIUM_CEF_VAAPI=1" not in session:
        raise RuntimeError("the session does not select the image's VA-API backend")
    if "-cef-enable-vaapi" not in (root / "usr/local/libexec/kernarium-steam.py").read_text():
        raise RuntimeError("the launcher never enables VA-API decode in the web helper")
    for executable in ("usr/bin/startxfce4", "usr/bin/gnome-session", "usr/bin/startplasma-wayland"):
        if (root / executable).exists():
            raise RuntimeError(f"desktop environment was installed: {executable}")
    if not list((root / "usr/share/vulkan/icd.d").glob("*.json")):
        raise RuntimeError("Mesa Vulkan ICDs are absent")
    graphics = root / "usr/share/uml-vulkan/guest-runtime.json"
    if not graphics.is_file():
        raise RuntimeError("the guest graphics runtime is not installed")
    recorded = json.loads(graphics.read_text())
    for record in recorded["installed_files"]:
        path = root / record["path"].lstrip("/")
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if path.is_symlink() or digest != record["sha256"]:
            raise RuntimeError(f"installed Vulkan runtime differs: {path}")
    for relative, target in recorded["symlinks"].items():
        if os.readlink(root / relative.lstrip("/")) != target:
            raise RuntimeError(f"installed Vulkan link differs: {relative}")
    if sorted(path.name for path in (root / "usr/share/vulkan/icd.d").glob("*.json")) != ["virtio_icd.json"]:
        raise RuntimeError("Venus image contains an alternate Vulkan ICD")
    if recorded["architecture"]["debian"] != "amd64":
        raise RuntimeError("installed Vulkan runtime is for another architecture")
    return sorted(entries)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path, help="the system image's tree")
    parser.add_argument("--seed", required=True, type=Path, help="the seed image's tree")
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    entries = inventory(args.root.resolve(strict=True), args.seed.resolve(strict=True))
    args.output.write_text("path\tformat\tarchitecture\n" + "".join("\t".join(row) + "\n" for row in entries))
    print(f"Verified {len(entries)} Steam x86-64 binaries")


if __name__ == "__main__":
    main()
