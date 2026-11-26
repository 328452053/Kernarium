#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Mount persistent data without making the immutable root writable.

The image is three block devices: the system image (read-only root), the data
disk (one ext4 partition) and the seed image (Valve's client, read-only). The
data disk's layout is versioned (DATA_LAYOUT); only this script changes it, and
only by raising the version.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import os
from pathlib import Path
import shutil
import subprocess
import time

IMAGE = Path("/usr/share/uml-steam")
SEED_DEVICE = Path("/dev/ubdc")
SEED_MOUNT = IMAGE / "seed"
DATA = Path("/userdata")
STATUS = Path("/run/kernarium-progress.status")
NEW_DISK = b"KERNARIUM NEW USER DATA v1\n"
# The data disk's layout version. The host records the same number
# (metadata/disk-policy.json) and refuses a disk of a newer layout.
#   1: the prototype, which bound the whole of /var from the disk.
#   2: only the user-owned subtrees below are bound; the rest of /var belongs
#      to the image and changes with it.
DATA_LAYOUT = 2
LAYOUT_FILE = ".layout"
USER_VAR = ("log", "cache", "tmp", "spool", "lib/systemd", "lib/private", "lib/dbus", "lib/polkit-1")
USER = (1000, 1000)
STEAM = Path("home/uml/.local/share/Steam")
# The overlay mounts with directory renames enabled, which the kernel leaves
# off by default and Steam's updater needs; the plain form is the fallback.
OVERLAY_OPTIONS = ("redirect_dir=on", "")


def status(message: str, fraction: float | None = None) -> None:
    temporary = STATUS.with_suffix(".new")
    temporary.write_text(f"{fraction if fraction is not None else -1}\n{message.replace(chr(10), chr(32))}\n")
    temporary.replace(STATUS)


def run(*args: str, timeout: int = 120) -> None:
    subprocess.run(args, check=True, timeout=timeout)


def seed_tree(source: Path, destination: Path, caption: str) -> None:
    """Copy `source` to the absent `destination`, owner and mode kept, atomically."""
    if destination.exists():
        return
    temporary = destination.with_name("." + destination.name + ".kernarium-seed")
    if temporary.exists():
        # Only this interrupted first-copy staging directory is disposable.
        shutil.rmtree(temporary)
    files = [p for p in source.rglob("*") if p.is_file() and not p.is_symlink()]
    total = sum(p.stat().st_size for p in files)
    copied = 0

    def copy(src: str, dst: str) -> str:
        nonlocal copied
        with open(src, "rb") as incoming, open(dst, "wb") as outgoing:
            while chunk := incoming.read(4 << 20):
                outgoing.write(chunk)
                copied += len(chunk)
                status(caption, copied / max(total, 1))
        shutil.copystat(src, dst)
        info = os.stat(src)
        os.chown(dst, info.st_uid, info.st_gid)
        return dst

    temporary.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, temporary, symlinks=True, copy_function=copy)
    status("Finishing initial setup")
    for base, directories, names in os.walk(source):
        for entry in [Path(base), *(Path(base) / name for name in directories + names)]:
            target = temporary / entry.relative_to(source)
            info = entry.lstat()
            os.chown(target, info.st_uid, info.st_gid, follow_symlinks=False)
    os.sync()
    temporary.rename(destination)
    os.sync()


def check_filesystem(device: Path) -> None:
    identified = subprocess.run(["blkid", "-p", "-s", "TYPE", "-o", "value", str(device)],
                                capture_output=True, text=True, timeout=15)
    # blkid may identify the enclosing GPT entry successfully while returning
    # no TYPE for an unformatted partition. Only our marker permits mkfs.
    if identified.returncode in (0, 2) and not identified.stdout.strip():
        with device.open("rb") as stream:
            stream.seek(1024)
            marker = stream.read(len(NEW_DISK))
        if marker != NEW_DISK:
            raise RuntimeError("User-data filesystem is unrecognized. The disk has been preserved for repair.")
        status("Creating your data partition")
        run("mkfs.ext4", "-q", "-b", "4096", "-m", "0", "-L", "kernarium-data",
            "-E", "lazy_itable_init=1,lazy_journal_init=1", str(device))
    elif identified.returncode != 0 or identified.stdout.strip() != "ext4":
        raise RuntimeError("User-data partition is not ext4. The disk has been preserved.")
    status("Checking your data")
    checked = subprocess.run(["e2fsck", "-p", str(device)], timeout=180)
    if checked.returncode not in (0, 1):
        raise RuntimeError("Your data needs filesystem repair. The disk has been preserved; it was not erased.")


def settle_layout(data: Path) -> int:
    """Return the layout the disk had, and record DATA_LAYOUT on it.

    A disk without a marker is a new one (0), or a version 1 disk that has a
    home. A disk of a newer layout is refused untouched.
    """
    marker = data / LAYOUT_FILE
    if marker.exists():
        try:
            found = int(marker.read_text().strip())
        except ValueError:
            raise RuntimeError("The data layout record is unreadable. The disk has been preserved.") from None
    else:
        found = 1 if (data / "home").exists() else 0
    if found > DATA_LAYOUT:
        raise RuntimeError("This data disk is from a newer version. Update the app to use it.")
    if found != DATA_LAYOUT:
        # Version 1 to 2 moves nothing: version 2 reuses the paths it shares
        # with version 1 and leaves the rest of the old var in place, unused.
        staged = marker.with_name(marker.name + ".new")
        staged.write_text(f"{DATA_LAYOUT}\n")
        staged.replace(marker)
    return found


def bind_user_var(data: Path, var: Path = Path("/var")) -> list[str]:
    """Bind each user-owned /var subtree from the disk; the image keeps the rest."""
    bound = []
    for name in USER_VAR:
        image = var / name
        if not image.is_dir() or image.is_symlink():
            continue
        persistent = data / "var" / name
        if not persistent.exists():
            persistent.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(["cp", "-a", str(image), str(persistent)], check=True, timeout=120)
        run("mount", "--bind", str(persistent), str(image))
        bound.append(name)
    return bound


def mount_seed() -> None:
    deadline = time.monotonic() + 30
    while not SEED_DEVICE.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("The bundled Steam client image is missing. Reinstall the app.")
        time.sleep(0.1)
    run("mount", "-t", "erofs", "-o", "ro", str(SEED_DEVICE), str(SEED_MOUNT))


def home_mode() -> str:
    mode = (IMAGE / "home-mode").read_text().strip()
    if mode not in ("overlay", "copy"):
        raise RuntimeError("The image names no known home mode.")
    return mode


def mount_steam_overlay(data: Path, steam: Path) -> None:
    """~/.local/share/Steam: the seed below, the data disk's own layer above."""
    upper, work = data / "steam/upper", data / "steam/work"
    for directory, mode in ((upper, 0o755), (work, 0o700)):
        directory.mkdir(parents=True, exist_ok=True)
        directory.chmod(mode)
    os.chown(upper, *USER)
    steam.mkdir(parents=True, exist_ok=True)
    os.chown(steam, *USER)
    lower = f"lowerdir={SEED_MOUNT},upperdir={upper},workdir={work}"
    last = None
    for extra in OVERLAY_OPTIONS:
        options = f"{lower},{extra}" if extra else lower
        try:
            run("mount", "-t", "overlay", "overlay", "-o", options, str(steam))
            return
        except subprocess.CalledProcessError as error:
            last = error
    raise RuntimeError("Steam's overlay could not be mounted.") from last


def prepare() -> None:
    status("Preparing your storage")
    device = Path("/dev/ubdb1")
    deadline = time.monotonic() + 30
    while not device.exists():
        if time.monotonic() >= deadline:
            raise RuntimeError("User-data disk is missing. Attach the Kernarium data disk and restart.")
        time.sleep(0.1)
    check_filesystem(device)
    run("mount", "-t", "ext4", "-o", "noatime", str(device), str(DATA))
    settle_layout(DATA)
    mount_seed()
    bind_user_var(DATA)
    (DATA / "home").mkdir(exist_ok=True)
    # The skeleton is what a new home holds besides Steam itself: a few links.
    seed_tree(IMAGE / "home-skel/uml", DATA / "home/uml", "Preparing your home")
    mode = home_mode()
    if mode == "copy":
        seed_tree(SEED_MOUNT, DATA / STEAM, "Installing Steam • copying bundled client")
    run("mount", "--bind", str(DATA / "home"), "/home")
    if mode == "overlay":
        status("Preparing Steam")
        mount_steam_overlay(DATA, Path("/") / STEAM)
    (DATA / "root").mkdir(exist_ok=True, mode=0o700)
    run("mount", "--bind", str(DATA / "root"), "/root")
    machine_id = Path("/var/lib/dbus/machine-id")
    if not machine_id.exists() or not machine_id.read_text().strip():
        import uuid
        machine_id.parent.mkdir(parents=True, exist_ok=True)
        machine_id.write_text(uuid.uuid4().hex + "\n")
    status("Starting Steam")


def main() -> None:
    status("Starting Kernarium")
    Path("/run/kernarium-cache").mkdir(exist_ok=True)
    splash = subprocess.Popen(["/usr/local/libexec/kernarium-screen", "--framebuffer"],
                              env={**os.environ, "XDG_CACHE_HOME": "/run/kernarium-cache"})
    Path("/run/kernarium-splash.pid").write_text(str(splash.pid))
    try:
        prepare()
    except Exception as error:
        status(str(error))
        print(f"Kernarium boot failed: {error}", flush=True)
        # Keep the error visible while exposing recovery on the serial console.
        os.execv("/bin/sh", ["/bin/sh"])
    os.execv("/lib/systemd/systemd", ["/lib/systemd/systemd"])


if __name__ == "__main__":
    main()
