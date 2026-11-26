#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Audit the Deckarium image: the system tree holds no file of Valve's but the installer."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import steam_inputs as lockfile  # noqa: E402

ELF_MACHINES = {3: "I386", 62: "AMD64", 183: "AArch64"}
REQUIRED_ELF = (
    "usr/local/libexec/kernarium-screen",
    "usr/bin/lsof",
    "usr/games/gamescope",
    "usr/games/gamescopereaper",
)
# The one file of Valve's the image carries: the native client's own installer.
INSTALLER_DIRECTORY = "usr/share/uml-steam/installer"
INSTALLER = f"{INSTALLER_DIRECTORY}/{lockfile.INSTALLER_MEMBER}"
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
# Names only Valve's client carries. The system image holds none of them but
# the installer's own path: the client is downloaded onto the data disk.
VALVE_NAMES = frozenset({
    "steamwebhelper", "steamclient.so", "steamclient64.so", "libcef.so", "libsteam_api.so",
    "chromehtml.so", "steamerrorreporter", "steam.sh", "steam_msg.sh", "steamrt64", "steamrt32",
    "ubuntu12_32", "ubuntu12_64", "steam-runtime-steamrt-amd64",
})
USER_VAR = ("log", "cache", "tmp", "spool", "lib/systemd", "lib/private", "lib/dbus", "lib/polkit-1")


def walk_elf(root: Path) -> dict[str, str]:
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
            if machine == 3:
                raise RuntimeError(f"unexpected i386 ELF payload: {relative}")
            observed[relative] = ELF_MACHINES[machine]
    return observed


def check_installer(root: Path, lock: dict) -> None:
    """The installer is the one binary the lock pins, and the only file in its directory."""
    directory = root / INSTALLER_DIRECTORY
    if directory.is_symlink() or not directory.is_dir():
        raise RuntimeError("the image has no installer directory")
    found = sorted(path.relative_to(directory).as_posix() for path in directory.rglob("*"))
    if found != ["steamrt64", "steamrt64/steam"]:
        raise RuntimeError(f"the installer directory holds more than the installer: {found}")
    installer = root / INSTALLER
    status = installer.lstat()
    if not stat.S_ISREG(status.st_mode) or stat.S_IMODE(status.st_mode) != 0o755:
        raise RuntimeError("the installer is not a regular executable file")
    data = installer.read_bytes()
    try:
        lockfile.check_installer_member(data, lock)
    except RuntimeError:
        raise RuntimeError("the image's installer is not the binary the lock pins") from None


def valve_files(root: Path) -> list[str]:
    """Every path whose name only Valve's client carries, except the installer's own."""
    allowed = {INSTALLER, str(Path(INSTALLER).parent)}
    found = []
    for directory, directories, names in os.walk(root, followlinks=False):
        for name in (*directories, *names):
            relative = (Path(directory) / name).relative_to(root).as_posix()
            if name in VALVE_NAMES and relative not in allowed:
                found.append(relative)
    return sorted(found)


def installer_copies(root: Path, lock: dict) -> list[str]:
    """Every file but the installer itself that is byte for byte the installer, whatever its name."""
    found = []
    for directory, _, names in os.walk(root, followlinks=False):
        for name in names:
            path = Path(directory) / name
            relative = path.relative_to(root).as_posix()
            status = path.lstat()
            if (relative != INSTALLER and stat.S_ISREG(status.st_mode)
                    and status.st_size == lock["steam_installer_member_size"]
                    and lockfile.sha256_file(path) == lock["steam_installer_member_sha256"]):
                found.append(relative)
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
    runtime_pointer = root / "etc/udev/rules.d/70-uml-kernarium-pointer.rules"
    if not runtime_pointer.is_file() or not all(
            word in runtime_pointer.read_text() for word in ("Kernarium Pointer", "LIBINPUT_IGNORE_DEVICE")):
        raise RuntimeError("the udev rule that keeps the runtime's absolute pointer from libinput is absent or incomplete")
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
    if "def place_installer" not in storage:
        raise RuntimeError("the storage stage does not place the installer on the data disk")
    if (root / "usr/share/uml-steam/seed").exists() or (root / "usr/share/uml-steam/home-mode").exists():
        raise RuntimeError("the image still carries the seed's mount point or home mode")
    for name in USER_VAR:
        if not (root / "var" / name).is_dir():
            raise RuntimeError(f"the data disk's /var/{name} has no mount point in the image")
    if not (root / "usr/share/uml-steam/home-skel/uml/.steam/steam").is_symlink():
        raise RuntimeError("the home skeleton lacks Steam's links")
    if (root / "var/lib/dpkg").is_symlink():
        raise RuntimeError("the package database must stay in the image's own /var")


def inventory(root: Path, lock: dict) -> list[tuple[str, str, str]]:
    """Audit the system tree; return the rows of the binary inventory."""
    observed = walk_elf(root)
    entries = [(relative, "ELF", machine) for relative, machine in observed.items()]
    leaked = valve_files(root)
    if leaked:
        raise RuntimeError(f"the system image holds files of Valve's besides the installer: {leaked[:5]}")
    copies = installer_copies(root, lock)
    if copies:
        raise RuntimeError(f"the installer is also elsewhere in the image: {copies[:5]}")
    check_installer(root, lock)
    if observed.get(INSTALLER) != "AMD64":
        raise RuntimeError("the installer is absent or foreign")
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
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    entries = inventory(args.root.resolve(strict=True), lockfile.read_lock())
    args.output.write_text("path\tformat\tarchitecture\n" + "".join("\t".join(row) + "\n" for row in entries))
    print(f"Verified {len(entries)} Steam x86-64 binaries")


if __name__ == "__main__":
    main()
