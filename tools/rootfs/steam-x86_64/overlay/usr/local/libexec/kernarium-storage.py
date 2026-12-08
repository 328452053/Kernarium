#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Mount persistent data without making the immutable root writable.

The image is two block devices: the system image (read-only root) and the data
disk (one ext4 partition). The data disk holds the home, so Valve's client
lives there: the system image carries only Valve's installer, which this
script copies into a home that has no client binary. The data disk's layout is
versioned (DATA_LAYOUT); only this script changes it, and only by raising the
version.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import contextlib
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

from kernarium_markers import emit

IMAGE = Path("/usr/share/uml-steam")
INSTALLER = IMAGE / "installer"
CLIENT_BINARY = Path("steamrt64/steam")
DATA = Path("/userdata")
STATUS = Path("/run/kernarium-progress.status")
MOUNTINFO = Path("/proc/self/mountinfo")
NEW_DISK = b"KERNARIUM NEW USER DATA v1\n"
REPAIR_MESSAGE = "Your data needs filesystem repair. The disk has been preserved; it was not erased."
# The data disk's layout version. The host records the same number
# (metadata/disk-policy.json) and refuses a disk of a newer layout.
#   1: the prototype, which bound the whole of /var from the disk.
#   2: only the user-owned subtrees below are bound; the rest of /var belongs
#      to the image and changes with it. Steam's client is a plain directory
#      of the home.
DATA_LAYOUT = 2
LAYOUT_FILE = ".layout"
USER_VAR = ("log", "cache", "tmp", "spool", "lib/systemd", "lib/private", "lib/dbus", "lib/polkit-1")
# What a /var subtree the disk cannot supply becomes for one start: a tmpfs of this size seeded from the
# image. The image's subtrees are a few MiB together; the bound caps what a session may write into each.
VAR_TMPFS_SIZE = "32m"
VAR_SCRATCH = Path("/run/kernarium-var")
USER = (1000, 1000)
USER_NAME = "uml"
STEAM = Path("home/uml/.local/share/Steam")
# A lookup that fails for any reason but "not there" is retried this often, this far apart, and then stops the boot.
LOOKUP_ATTEMPTS = 3
LOOKUP_PAUSE = 0.5


def status(message: str, fraction: float | None = None) -> None:
    temporary = STATUS.with_suffix(".new")
    temporary.write_text(f"{fraction if fraction is not None else -1}\n{message.replace(chr(10), chr(32))}\n")
    temporary.replace(STATUS)


def run(*args: str, timeout: int = 120) -> None:
    subprocess.run(args, check=True, timeout=timeout)


class DiskUnreadable(RuntimeError):
    """A lookup on the data disk failed for a reason other than "not there": it cannot be read right now.

    Nothing was changed, and nothing may be inferred from it (an empty home, an older layout), so the boot
    stops with this message.
    """


def lookup(path: Path) -> os.stat_result | None:
    """`lstat` of `path`, or None when it is not there.

    Only FileNotFoundError means "not there". Any other error is retried a few times, then raises
    DiskUnreadable: a disk that cannot be read must never look like one that holds nothing.
    """
    failure: OSError | None = None
    for attempt in range(LOOKUP_ATTEMPTS):
        try:
            return os.lstat(path)
        except FileNotFoundError:
            return None
        except OSError as error:
            failure = error
            if attempt + 1 < LOOKUP_ATTEMPTS:
                time.sleep(LOOKUP_PAUSE)
    raise DiskUnreadable(f"The data disk could not be read at {path}: {failure}. "
                         "Nothing on it was changed. Restart to try again.")


def present(path: Path) -> bool:
    return lookup(path) is not None


def read_record(path: Path) -> str:
    """The text of the regular file `path`; a read that keeps failing raises DiskUnreadable."""
    failure: OSError | None = None
    for attempt in range(LOOKUP_ATTEMPTS):
        try:
            return path.read_text()
        except OSError as error:
            failure = error
            if attempt + 1 < LOOKUP_ATTEMPTS:
                time.sleep(LOOKUP_PAUSE)
    raise DiskUnreadable(f"The data disk could not be read at {path}: {failure}. "
                         "Nothing on it was changed. Restart to try again.")


def seed_tree(source: Path, destination: Path, caption: str) -> None:
    """Copy `source` to the absent `destination`, owner and mode kept, atomically."""
    if present(destination):
        return
    temporary = destination.with_name("." + destination.name + ".kernarium-seed")
    if present(temporary):
        # Only this interrupted first-copy staging entry is disposable, and never followed.
        if temporary.is_symlink() or not temporary.is_dir():
            temporary.unlink()
        else:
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
    else:
        # Preen can write even when it later diagnoses truncated geometry.
        try:
            checked_geometry(device)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            print(f"Kernarium: data disk geometry refused: {error}", flush=True)
            raise RuntimeError(REPAIR_MESSAGE) from error
    status("Checking your data")
    checked = subprocess.run(["e2fsck", "-p", str(device)], timeout=180)
    if checked.returncode not in (0, 1):
        raise RuntimeError(REPAIR_MESSAGE)


def device_mounts(device: Path) -> list[list[str]]:
    """Match mountinfo by device number, including mounts made through aliases."""
    info = device.stat()
    if not stat.S_ISBLK(info.st_mode):
        raise RuntimeError(f"{device} is not a block device")
    number = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
    return [fields for line in MOUNTINFO.read_text().splitlines()
            if (fields := line.split())[2] == number]


def filesystem_size(device: Path) -> tuple[int, int]:
    result = subprocess.run(["dumpe2fs", "-h", str(device)], check=True,
                            capture_output=True, text=True, timeout=15,
                            env={**os.environ, "LC_ALL": "C"})
    count = re.findall(r"^Block count:[ \t]+([1-9][0-9]*)$", result.stdout, re.MULTILINE)
    size = re.findall(r"^Block size:[ \t]+([1-9][0-9]*)$", result.stdout, re.MULTILINE)
    if len(count) != 1 or len(size) != 1:
        raise RuntimeError("could not read the ext4 block count and size")
    return int(count[0]), int(size[0])


def checked_geometry(device: Path) -> tuple[int, int]:
    count, size = filesystem_size(device)
    capacity = subprocess.run(["blockdev", "--getsize64", str(device)], check=True,
                              capture_output=True, text=True, timeout=15)
    target = int(capacity.stdout.strip()) // size
    if target < count:
        raise RuntimeError("the data partition is smaller than its filesystem")
    return count, target


def grow_filesystem(device: Path) -> str:
    # PID 1 owns this mount and has not started systemd or exposed the disk
    # through any bind mount. Accept only that one mount of this device.
    mounts = device_mounts(device)
    if len(mounts) != 1 or mounts[0][3:5] != ["/", str(DATA)]:
        raise RuntimeError("the data disk is not mounted exclusively by the storage stage")
    mount = mounts[0]
    filesystem, _, super_options = mount[mount.index("-") + 1:]
    if filesystem != "ext4" or any("rw" not in opts.split(",") for opts in (mount[5], super_options)):
        raise RuntimeError("the data disk is not mounted exclusively read-write by the storage stage")
    count, target = checked_geometry(device)
    if target == count:
        return "unchanged"
    # An explicit target uses filesystem blocks. Online ext4 resize cannot shrink.
    run("resize2fs", str(device), str(target), timeout=180)
    if filesystem_size(device)[0] <= count:
        raise RuntimeError("resize2fs did not increase the ext4 block count")
    return "grown"


def real_directory(path: Path) -> None:
    """`path` is a directory and not a link; a disk whose persistent paths are otherwise is not ours."""
    info = lookup(path)
    if info is None:
        raise DiskUnreadable(f"{path} on the data disk vanished while it was checked. "
                             "Nothing on it was changed. Restart to try again.")
    if not stat.S_ISDIR(info.st_mode):
        raise RuntimeError(f"{path} on the data disk is not a directory. The disk has been preserved.")


def real_ancestors(root: Path, relative: Path) -> None:
    """Every component of `relative` below `root` that exists is a real directory, the last one included.

    `lstat` follows the links of the components before the last, so each one is
    asked for itself: a link anywhere on the way is a disk that is not ours.
    """
    current = root
    for part in relative.parts:
        current = current / part
        if not present(current):
            return
        real_directory(current)


def persistent_directory(path: Path, mode: int = 0o755) -> None:
    """`path` of the data disk is a real directory: an existing one is checked, an absent one is made."""
    if present(path):
        real_directory(path)
        return
    try:
        os.mkdir(path, mode)
    except FileExistsError:
        real_directory(path)


def write_record(directory: Path, name: str, text: str) -> None:
    """Replace the regular file `name` of `directory` with `text`, through no link and atomically."""
    staged = name + ".new"
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged, dir_fd=descriptor)
        out = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644,
                      dir_fd=descriptor)
        with os.fdopen(out, "w") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.rename(staged, name, src_dir_fd=descriptor, dst_dir_fd=descriptor)
    finally:
        os.close(descriptor)


def settle_layout(data: Path) -> int:
    """Return the layout the disk had, and record DATA_LAYOUT on it.

    A disk without a marker is a new one (0), or a version 1 disk that has a
    home. A disk of a newer layout is refused untouched. Only a record that is not
    there means "no marker": one that cannot be looked up or read stops the boot.
    """
    marker = data / LAYOUT_FILE
    info = lookup(marker)
    if info is not None:
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("The data layout record is not a regular file. The disk has been preserved.")
        try:
            found = int(read_record(marker).strip())
        except ValueError:
            raise RuntimeError("The data layout record is unreadable. The disk has been preserved.") from None
    else:
        found = 1 if present(data / "home") else 0
    if found > DATA_LAYOUT:
        raise RuntimeError("This data disk is from a newer version. Update the app to use it.")
    if found != DATA_LAYOUT:
        # Version 1 to 2 moves nothing: version 2 reuses the paths it shares
        # with version 1 and leaves the rest of the old var in place, unused. A full disk
        # cannot take the record: that is logged and the boot goes on, and a later start writes it.
        try:
            write_record(data, LAYOUT_FILE, f"{DATA_LAYOUT}\n")
        except OSError as error:
            print(f"Kernarium: the data layout record was not written: {error}", flush=True)
    return found


def seed_var(image: Path, persistent: Path) -> None:
    """Seed the absent `persistent` with the image's subtree: staged beside it, renamed into place when complete.

    A start that ends before the rename (a full disk, or the app ended while the copy ran) leaves only a
    staging entry, which the next start removes first, so `persistent` is never half copied. A staging
    entry that is not a real directory is a disk that is not ours and raises. The completeness record is
    written after the rename; a tree renamed but not yet recorded is topped up, and recorded, at the next start.
    """
    staged = persistent.with_name("." + persistent.name + ".kernarium-seed")
    persistent.parent.mkdir(parents=True, exist_ok=True)
    if present(staged):
        real_directory(staged)
        shutil.rmtree(staged)
    try:
        os.mkdir(staged, 0o700)
        subprocess.run(["cp", "-a", f"{image}/.", str(staged)], check=True, timeout=120)
        info = image.stat()
        os.chown(staged, info.st_uid, info.st_gid)
        os.chmod(staged, stat.S_IMODE(info.st_mode))
        os.sync()
        os.rename(staged, persistent)
    except BaseException:
        with contextlib.suppress(OSError):
            shutil.rmtree(staged)
        raise
    os.sync()
    try:
        mark_complete(persistent)
    except OSError as error:
        print(f"Kernarium: {persistent} is whole but its completeness record was not written: {error}", flush=True)


def complete_record(persistent: Path) -> Path:
    """Where the record that `persistent` was seeded whole is kept: beside it, so the session never sees it."""
    return persistent.with_name("." + persistent.name + ".kernarium-complete")


def is_complete(persistent: Path) -> bool:
    """Whether this image seeded `persistent` whole. A record that is not a regular file is a disk that is not ours."""
    info = lookup(complete_record(persistent))
    if info is None:
        return False
    if not stat.S_ISREG(info.st_mode):
        raise RuntimeError(f"{complete_record(persistent)} on the data disk is not a regular file. "
                           "The disk has been preserved.")
    return True


def mark_complete(persistent: Path) -> None:
    record = complete_record(persistent)
    write_record(record.parent, record.name, f"{DATA_LAYOUT}\n")


def discard(path: Path) -> None:
    """Remove the staging entry `path`, a directory or anything else, following no link."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def copy_entry(source: Path, target: Path) -> None:
    """Copy the image's entry `source` to the absent `target`, whole or not at all.

    The copy is staged beside `target` and renamed into place, so a copy that fails or is cut leaves no
    partial entry under the real name, which a later top-up would take for the user's. A staging entry an
    interrupted copy left is this stage's own and is removed first.
    """
    staged = target.with_name("." + target.name + ".kernarium-seed")
    if present(staged):
        discard(staged)
    try:
        subprocess.run(["cp", "-a", str(source), str(staged)], check=True, timeout=120)
        os.sync()
        os.rename(staged, target)
    except BaseException:
        with contextlib.suppress(OSError):
            discard(staged)
        raise


def top_up(image: Path, persistent: Path) -> None:
    """Copy into `persistent` what the image's subtree holds and it lacks.

    Nothing that exists is overwritten or removed, and no link is followed: an entry that is there, of
    whatever kind, is the user's. A directory both have is entered; a missing entry is copied whole.
    """
    for entry in sorted(os.scandir(image), key=lambda found: found.name):
        target = persistent / entry.name
        info = lookup(target)
        if info is None:
            copy_entry(Path(entry.path), target)
        elif entry.is_dir(follow_symlinks=False) and stat.S_ISDIR(info.st_mode):
            top_up(Path(entry.path), target)


def complete_var(image: Path, name: str, persistent: Path) -> None:
    """Make a subtree this image did not record as whole (an earlier image's, possibly interrupted) whole.

    A failure leaves the subtree as it is, to be bound with one log line: the user's data wins, and a
    subtree that cannot be topped up is still better than none.
    """
    try:
        top_up(image, persistent)
        mark_complete(persistent)
    except (OSError, subprocess.SubprocessError, DiskUnreadable) as error:
        print(f"Kernarium: /var/{name} on the data disk was not completed from the image and is bound as it is: {error}",
              flush=True)


def memory_var(image: Path, name: str, scratch: Path = VAR_SCRATCH) -> bool:
    """Put a tmpfs seeded from the image's own `image` subtree at its path, for a start whose disk cannot supply it.

    The image is read-only, so a subtree the disk does not hold would otherwise be unwritable. The tmpfs is
    VAR_TMPFS_SIZE at most, takes memory only as it is used, and is gone at the next start, which seeds the
    disk again. False, with the image's read-only subtree left in place, when the tmpfs itself cannot be made.
    """
    mount = scratch / name.replace("/", "-")
    mounted = False
    try:
        mount.mkdir(parents=True, exist_ok=True)
        run("mount", "-t", "tmpfs", "-o", f"size={VAR_TMPFS_SIZE}", "tmpfs", str(mount))
        mounted = True
        subprocess.run(["cp", "-a", f"{image}/.", str(mount)], check=True, timeout=120)
        info = image.stat()
        os.chown(mount, info.st_uid, info.st_gid)
        os.chmod(mount, stat.S_IMODE(info.st_mode))
        run("mount", "--bind", str(mount), str(image))
    except (OSError, subprocess.SubprocessError) as error:
        print(f"Kernarium: /var/{name} stays the image's read-only copy: {error}", flush=True)
        if mounted:
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                run("umount", str(mount))
        return False
    # The bind keeps the tmpfs; the scratch name is only the way it was filled.
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        run("umount", str(mount))
    with contextlib.suppress(OSError):
        mount.rmdir()
    return True


def bind_user_var(data: Path, var: Path = Path("/var"), scratch: Path = VAR_SCRATCH) -> list[str]:
    """Bind each user-owned /var subtree from the disk, whole; the image keeps the rest.

    A subtree the disk cannot supply (a full disk: it cannot be made, copied or renamed into place) is not
    bound from the disk for this start. It is memory seeded from the image instead, and the boot goes on.
    A subtree already there that this image did not record as whole is topped up from the image and
    recorded, nothing overwritten. A disk that is not ours (a link on the way, a staging entry or a
    record that is not what it should be) raises, and so does a lookup that keeps failing.
    The names bound from the disk are returned.
    """
    bound = []
    for name in USER_VAR:
        image = var / name
        if not image.is_dir() or image.is_symlink():
            continue
        persistent = data / "var" / name
        # Every directory of the path that exists must be a real one, whether or not
        # the subtree itself does, or the bind and the copy would go through a link.
        real_ancestors(data, persistent.relative_to(data))
        if not present(persistent):
            try:
                seed_var(image, persistent)
            except (OSError, subprocess.SubprocessError) as error:
                print(f"Kernarium: /var/{name} was not seeded on the data disk, so it is memory this start: {error}",
                      flush=True)
                memory_var(image, name, scratch)
                continue
        elif not is_complete(persistent):
            complete_var(image, name, persistent)
        run("mount", "--bind", str(persistent), str(image))
        bound.append(name)
    return bound


DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def open_directory(parent: int, name: str) -> int:
    """Open the directory `name` below `parent` without following a link; make it, owned by the user, if absent."""
    try:
        return os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
    except FileNotFoundError:
        os.mkdir(name, 0o755, dir_fd=parent)
        descriptor = os.open(name, DIRECTORY_FLAGS, dir_fd=parent)
        os.fchown(descriptor, *USER)
        return descriptor


def session_groups() -> frozenset[int]:
    """The groups of the session user as the image defines them: its primary group and every group of the
    image's /etc/group that lists it, which is the list the session's login gives it."""
    try:
        return frozenset(os.getgrouplist(USER_NAME, USER[1]))
    except OSError:
        return frozenset({USER[1]})


def runnable_by_user(info: os.stat_result) -> bool:
    """Whether the session user may execute the file `info` describes.

    The class that decides is the user's own (owner), else any of its groups (the primary and the
    supplementary ones), else everyone else; an execute bit of another class does not count. The
    stage is root and cannot ask the kernel as the user, so it applies the same rule the kernel does.
    """
    if info.st_uid == USER[0]:
        return bool(info.st_mode & stat.S_IXUSR)
    if info.st_gid in session_groups():
        return bool(info.st_mode & stat.S_IXGRP)
    return bool(info.st_mode & stat.S_IXOTH)


def usable_client(parent: int, name: str) -> bool | None:
    """Whether the leaf `name` is a client the stage leaves alone: a regular, non-empty file the user can execute.

    None is an entry the stage cannot replace by renaming a file over it (a directory).
    A link, an empty file, or a file the session user may not execute (no execute
    bit of the class that applies to it) is not a client Steam could run, and Steam
    itself creates none; the stage replaces it. A client that Steam updated is a
    regular file the user can execute, and is never overwritten.
    """
    try:
        info = os.stat(name, dir_fd=parent, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if stat.S_ISDIR(info.st_mode):
        return None
    return stat.S_ISREG(info.st_mode) and info.st_size > 0 and runnable_by_user(info)


def place_installer(data: Path) -> None:
    """Put Valve's installer in a home that has no usable client binary.

    That is a new home, or one whose client was removed. The client's own
    updater downloads and installs everything else when it starts; a home that
    has a client binary is left alone, since the client replaces the installer
    by updating itself.

    The home belongs to the user and this runs as root, so no entry below it is
    followed through a link: each directory is opened from its parent with
    O_NOFOLLOW, the staging file is created exclusively, and its owner and mode are
    set through its descriptor before it is renamed into place. A failure (a full
    disk, a directory or a special file where an entry belongs) is logged, leaves no
    partial binary, and does not stop the boot; the launcher then says that Steam
    has no installer.
    """
    staged = "." + CLIENT_BINARY.name + ".kernarium-installer"
    descriptors: list[int] = []
    try:
        current = os.open(data, DIRECTORY_FLAGS & ~os.O_NOFOLLOW)
        descriptors.append(current)
        for part in (*STEAM.parts, *CLIENT_BINARY.parts[:-1]):
            current = open_directory(current, part)
            descriptors.append(current)
        leaf = CLIENT_BINARY.name
        usable = usable_client(current, leaf)
        if usable:
            return
        if usable is None:
            raise RuntimeError(f"{leaf} is a directory")
        status("Preparing Steam")
        with contextlib.suppress(FileNotFoundError):
            os.unlink(staged, dir_fd=current)
        out = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o700,
                      dir_fd=current)
        try:
            with open(INSTALLER / CLIENT_BINARY, "rb") as source, os.fdopen(out, "wb", closefd=False) as sink:
                shutil.copyfileobj(source, sink, 1 << 20)
            os.fchown(out, *USER)
            os.fchmod(out, 0o755)
            os.fsync(out)
            os.rename(staged, leaf, src_dir_fd=current, dst_dir_fd=current)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(staged, dir_fd=current)
            raise
        finally:
            os.close(out)
        os.fsync(current)
    except (OSError, RuntimeError) as error:
        print(f"Kernarium: Valve's installer was not placed on the data disk: {error}", flush=True)
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)


def prepare_home(data: Path) -> bool:
    """The home is a real directory of the disk, holds its skeleton, and has the installer.

    The skeleton is what a new home holds besides Steam itself: a few links.
    True means `data/home` may be bound at /home. False means the disk could
    not supply it (a full disk, logged): nothing is to be bound, so the image's
    own empty home stays, the session starts, and the launcher says that Steam
    has no installer. The next boot does all of it again. A disk whose home is
    not a real directory is not ours, and one whose home cannot be looked up is
    unreadable: both raise, so the empty home never covers a library.
    """
    home = data / "home"
    try:
        persistent_directory(home)
    except OSError as error:
        print(f"Kernarium: the home was not made on the data disk: {error}", flush=True)
        return False
    try:
        seed_tree(IMAGE / "home-skel/uml", home / "uml", "Preparing your home")
    except OSError as error:
        print(f"Kernarium: the home skeleton was not placed on the data disk: {error}", flush=True)
        return False
    info = lookup(home / "uml")
    if info is None or not stat.S_ISDIR(info.st_mode):
        print("Kernarium: the user's home on the data disk is not a directory; it is left as it is", flush=True)
        return False
    place_installer(data)
    return True


def prepare_root(data: Path) -> bool:
    """The root home is a real directory of the disk: True to bind it, False when a full disk could not make it."""
    try:
        persistent_directory(data / "root", 0o700)
    except OSError as error:
        print(f"Kernarium: the root home was not made on the data disk: {error}", flush=True)
        return False
    return True


def bind_persistent(data: Path, home: Path = Path("/home"), root: Path = Path("/root"),
                    machine_id: Path = Path("/var/lib/dbus/machine-id")) -> None:
    """Bind the user's home and the root home from the disk, each only when the disk supplied it.

    A full disk binds nothing it could not fill and never stops the boot: the
    image's own empty directories stay, and the session says what is missing.
    """
    if prepare_home(data):
        run("mount", "--bind", str(data / "home"), str(home))
    else:
        print("Kernarium: no home is bound; the session starts on the image's empty home", flush=True)
    if prepare_root(data):
        run("mount", "--bind", str(data / "root"), str(root))
    try:
        # A machine id that cannot be looked up or read is not a missing one: that stops the boot, unchanged.
        if lookup(machine_id) is None or not read_record(machine_id).strip():
            import uuid
            machine_id.parent.mkdir(parents=True, exist_ok=True)
            machine_id.write_text(uuid.uuid4().hex + "\n")
    except OSError as error:
        print(f"Kernarium: the machine id was not written: {error}", flush=True)


def prepare() -> None:
    status("Preparing your storage")
    device = Path("/dev/ubdb1")
    deadline = time.monotonic() + 30
    try:
        while not device.exists():
            if time.monotonic() >= deadline:
                raise RuntimeError("User-data disk is missing. Attach the Kernarium data disk and restart.")
            time.sleep(0.1)
        if device_mounts(device):
            print("Kernarium: the data disk is already mounted", flush=True)
            raise RuntimeError(REPAIR_MESSAGE)
        check_filesystem(device)
        run("mount", "-t", "ext4", "-o", "noatime", str(device), str(DATA))
        settle_layout(DATA)
    except Exception:
        # main logs the reason and leaves the existing recovery path in charge.
        emit("disk-growth refused")
        raise
    try:
        growth = grow_filesystem(device)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        print(f"Kernarium: data disk growth refused: {error}", flush=True)
        growth = "refused"
    emit(f"disk-growth {growth}")
    bind_user_var(DATA)
    bind_persistent(DATA)
    emit("stage game-disk-ready")
    status("Starting Steam")


def main() -> None:
    status("Starting Kernarium")
    Path("/run/kernarium-cache").mkdir(exist_ok=True)
    splash = subprocess.Popen(["/usr/local/libexec/kernarium-screen", "--framebuffer"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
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
