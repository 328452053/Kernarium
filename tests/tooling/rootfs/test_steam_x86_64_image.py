#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The Deckarium image producer: lock, audit, storage stage, launcher and provenance.

Nothing here builds an image: each case works on a synthetic tree, a synthetic
repository or a recorded command list.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import calendar
import ctypes
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import types
import unittest
from unittest import mock
import warnings
import zipfile
import zlib


ROOT = Path(__file__).resolve().parents[3]
PRODUCER = "tools/rootfs/steam-x86_64"
OVERLAY = ROOT / PRODUCER / "overlay"
SESSION = "usr/local/bin/steam-gaming-session"
LAUNCHER = "usr/local/libexec/kernarium-steam.py"
STORAGE = "usr/local/libexec/kernarium-storage.py"
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / PRODUCER))
import patch_series  # noqa: E402
import steam_inputs as lockfile  # noqa: E402


def load_tool(name: str, relative: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


image = load_tool("steam_x86_image", f"{PRODUCER}/verify-image.py")
inputs = load_tool("steam_x86_inputs_tool", f"{PRODUCER}/prepare-inputs.py")
boot = load_tool("steam_x86_boot", f"{PRODUCER}/boot.py")
record = load_tool("steam_x86_provenance", f"{PRODUCER}/provenance.py")
licences = load_tool("steam_x86_licences", f"{PRODUCER}/licences.py")
assemble = load_tool("steam_x86_assemble", f"{PRODUCER}/assemble-steam.py")
storage = load_tool("steam_x86_storage", f"{PRODUCER}/overlay/{STORAGE}")
session_launcher = load_tool("steam_x86_session_launcher", f"{PRODUCER}/overlay/{LAUNCHER}")
installer = load_tool("uml_vulkan_installer", "tools/rootfs/vulkan/install-runtime.py")
AMD64, I386, AARCH64 = 62, 3, 183


def write_elf(path: Path, machine: int) -> None:
    data = bytearray(64)
    data[:6] = b"\x7fELF\x02\x01"
    data[18:20] = machine.to_bytes(2, "little")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def list_seed(seed: Path) -> None:
    """Write the updater's list of installed files for a seed tree, derived from the tree itself."""
    entries = {}
    for directory, directories, names in os.walk(seed):
        for name in (*directories, *names):
            path = Path(directory) / name
            relative = path.relative_to(seed).as_posix()
            if relative == "package" or relative.startswith("package/"):
                continue
            if path.is_symlink():
                entries[relative] = (-2, 1000, zlib.crc32(os.readlink(path).encode()))
            elif path.is_dir():
                entries[relative + "/"] = (-1, 1000, 0)
            else:
                entries[relative] = (path.stat().st_size, 1000, zlib.crc32(path.read_bytes()))
    write(seed / "package/steam_client_steamrt64.installed", assemble.installed_listing(entries))


def fake_xlib(pointer: tuple[int, int], size: tuple[int, int] = (1280, 720), display: int = 1):
    """A libX11 stand-in that holds the pointer at `pointer` and records its warps."""
    warps: list[tuple[int, int]] = []

    def query_pointer(_display, _window, *replies):
        replies[2]._obj.value, replies[3]._obj.value = pointer
        return 1

    lib = types.SimpleNamespace(
        XOpenDisplay=lambda name: display,
        XDefaultScreen=lambda _display: 0,
        XDisplayWidth=lambda _display, _screen: size[0],
        XDisplayHeight=lambda _display, _screen: size[1],
        XRootWindow=lambda _display, _screen: 7,
        XQueryPointer=query_pointer,
        XWarpPointer=lambda _display, _source, _window, *rest: warps.append(tuple(rest[-2:])),
        XSync=lambda _display, _discard: 1,
        XCloseDisplay=lambda _display: warps.append(("closed",)))
    for function in vars(lib).values():
        function.restype = function.argtypes = None
    return lib, warps


def build_image(root: Path, seed: Path) -> None:
    """A system tree and a seed tree that satisfy every check, from the real overlay files."""
    for relative in (*image.REQUIRED_ELF, *image.REQUIRED_LIBRARIES):
        write_elf(root / relative, AMD64)
    for relative in image.REQUIRED_SEED_ELF:
        write_elf(seed / relative, AMD64)
    # The web helper's files, linked into steamrt64 as Valve's package lists do.
    write_elf(seed / "ubuntu12_64/libcef.so", AMD64)
    for name in ("icudtl.dat", "resources.pak"):
        write(seed / "ubuntu12_64" / name, "data\n")
    for relative in image.SEED_REACHABLE:
        (seed / relative).symlink_to("../ubuntu12_64/" + Path(relative).name)
    write(seed / "package/steam_client_steamrt64.manifest", "manifest\n")
    write(root / "usr/local/bin/steam", 'exec "$steam/steamrt64/steam" "$@"\n')
    write(root / "etc/udev/rules.d/70-uml-virtio-video.rules", 'SUBSYSTEM=="video4linux", SYMLINK+="video-dec%n"\n')
    write(root / "usr/share/vulkan/icd.d/virtio_icd.json", "{}\n")
    for path in OVERLAY.rglob("*"):
        if not path.is_file() or path.is_symlink():
            continue
        relative = path.relative_to(OVERLAY)
        if relative.as_posix() in (SESSION, LAUNCHER, STORAGE, "usr/local/libexec/steam-shutdown") \
                or relative.parts[:2] in (("etc", "udev"), ("etc", "systemd")):
            destination = root / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(path.read_bytes())
            destination.chmod(path.stat().st_mode & 0o777)
    for unit in (ROOT / PRODUCER / "enabled-units.txt").read_text().splitlines():
        if unit.strip() and not unit.startswith("#"):
            write(root / "etc/systemd/system/graphical.target.wants" / unit.strip(), "")
    policy = json.loads((ROOT / PRODUCER / "metadata/disk-policy.json").read_text())
    write(root / "usr/share/uml-steam/data-layout", f"{policy['data_layout']}\n")
    write(root / "usr/share/uml-steam/home-mode", "overlay\n")
    (root / "usr/share/uml-steam/seed").mkdir(parents=True, exist_ok=True)
    for name in image.USER_VAR:
        (root / "var" / name).mkdir(parents=True, exist_ok=True)
    skeleton = root / "usr/share/uml-steam/home-skel/uml/.steam"
    skeleton.mkdir(parents=True, exist_ok=True)
    (skeleton / "steam").symlink_to("../.local/share/Steam")
    library = root / "usr/lib/x86_64-linux-gnu/libvulkan.so.1.4.0"
    write_elf(library, AMD64)
    write(root / "usr/share/uml-vulkan/guest-runtime.json", json.dumps({
        "architecture": {"debian": "amd64"},
        "installed_files": [{"path": "/usr/lib/x86_64-linux-gnu/libvulkan.so.1.4.0",
                             "sha256": hashlib.sha256(library.read_bytes()).hexdigest()}],
        "symlinks": {}}))
    list_seed(seed)


class ImageAudit(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.directory / "root"
        self.seed = self.directory / "seed"
        build_image(self.root, self.seed)

    def audit(self):
        # Each test changes the seed to exercise one condition; the list of
        # installed files follows, and its own tests are InstalledList's.
        list_seed(self.seed)
        return image.inventory(self.root, self.seed)

    def test_complete_image_is_accepted(self) -> None:
        entries = self.audit()
        self.assertTrue(entries)
        self.assertTrue(all(row[2] == "AMD64" for row in entries))
        self.assertIn(("seed:steamrt64/steam", "ELF", "AMD64"), entries)

    def test_the_web_helpers_files_must_be_reachable_from_steamrt64(self) -> None:
        (self.seed / "steamrt64/libcef.so").unlink()
        with self.assertRaisesRegex(RuntimeError, "cannot reach steamrt64/libcef.so"):
            self.audit()
        (self.seed / "steamrt64/libcef.so").symlink_to("../ubuntu12_64/missing.so")
        with self.assertRaisesRegex(RuntimeError, "cannot reach steamrt64/libcef.so"):
            self.audit()

    def test_a_seed_name_must_not_keep_a_zip_path_separator(self) -> None:
        write(self.seed / "steamui\\css", "")
        with self.assertRaisesRegex(RuntimeError, "zip path separator"):
            self.audit()

    def test_bundled_steam_i386_is_retained_in_the_seed_only(self) -> None:
        write_elf(self.seed / "steamrt64/pv-runtime/lib/libsteam.so", I386)
        self.assertIn(("seed:steamrt64/pv-runtime/lib/libsteam.so", "ELF", "I386"), self.audit())
        write_elf(self.root / "usr/lib/i386-linux-gnu/libc.so.6", I386)
        with self.assertRaisesRegex(RuntimeError, "system i386"):
            self.audit()

    def test_a_seed_file_outside_the_bundled_paths_cannot_be_i386(self) -> None:
        write_elf(self.seed / "stray/libx.so", I386)
        with self.assertRaisesRegex(RuntimeError, "system i386"):
            self.audit()

    def test_foreign_architecture_is_rejected_in_the_system_and_the_seed(self) -> None:
        write_elf(self.root / "usr/bin/foreign", AARCH64)
        with self.assertRaisesRegex(RuntimeError, "foreign ELF"):
            self.audit()
        (self.root / "usr/bin/foreign").unlink()
        write_elf(self.seed / "steamrt64/foreign", AARCH64)
        with self.assertRaisesRegex(RuntimeError, "foreign ELF"):
            self.audit()

    def test_native_client_is_required_in_the_seed(self) -> None:
        write_elf(self.seed / "steamrt64/steam", I386)
        with self.assertRaisesRegex(RuntimeError, "absent or foreign"):
            self.audit()

    def test_the_system_image_holds_nothing_of_valves(self) -> None:
        for name in ("steamwebhelper", "libcef.so", "steamrt64"):
            with self.subTest(name=name):
                path = self.root / "usr/share/stray" / name
                write_elf(path, AMD64)
                with self.assertRaisesRegex(RuntimeError, "files of Valve's"):
                    self.audit()
                path.unlink()

    def test_bundled_compatibility_tool_is_rejected(self) -> None:
        (self.root / "opt/proton").mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError, "no compatibility tool"):
            self.audit()

    def test_desktop_environment_is_rejected(self) -> None:
        write_elf(self.root / "usr/bin/startplasma-wayland", AMD64)
        with self.assertRaisesRegex(RuntimeError, "desktop environment"):
            self.audit()

    def test_video_decode_wiring_is_required(self) -> None:
        (self.root / SESSION).write_text("#!/bin/sh\nexec true\n")
        with self.assertRaisesRegex(RuntimeError, "does not select"):
            self.audit()

    def test_launcher_must_enable_vaapi_decode(self) -> None:
        (self.root / LAUNCHER).write_text('subprocess.Popen(["/usr/local/bin/steam", "-gamepadui"])\n')
        with self.assertRaisesRegex(RuntimeError, "never enables VA-API"):
            self.audit()

    def test_installed_vulkan_runtime_must_match_its_record(self) -> None:
        metadata = self.root / "usr/share/uml-vulkan/guest-runtime.json"
        recorded = json.loads(metadata.read_text())
        recorded["installed_files"][0]["sha256"] = "00" * 32
        metadata.write_text(json.dumps(recorded))
        with self.assertRaisesRegex(RuntimeError, "Vulkan runtime differs"):
            self.audit()

    def test_the_guest_graphics_runtime_is_required(self) -> None:
        (self.root / "usr/share/uml-vulkan/guest-runtime.json").unlink()
        with self.assertRaisesRegex(RuntimeError, "graphics runtime is not installed"):
            self.audit()


class InstalledList(unittest.TestCase):
    """The seed's list of installed files is what keeps Valve's updater from downloading."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.seed = self.directory / "seed"
        build_image(self.directory / "root", self.seed)
        self.listing = self.seed / "package/steam_client_steamrt64.installed"

    def refused(self, message: str) -> None:
        with self.assertRaisesRegex(RuntimeError, message):
            image.check_installed(self.seed)

    def rewrite(self, change) -> None:
        """Replace the rows of the list and give it a valid footer again."""
        *rows, _, _, _ = self.listing.read_text().splitlines()
        rows = change(rows)
        body = "".join(row + "\n" for row in rows) + "OSVER=-184\nVERSION=3\n"
        self.listing.write_text(body + f"SHA1={hashlib.sha1(body.encode()).hexdigest().upper()}\n")

    def test_a_list_that_matches_the_tree_is_accepted(self) -> None:
        image.check_installed(self.seed)
        rows = self.listing.read_text().splitlines()
        self.assertIn("steamrt64/libcef.so,-2;1000;%d" % zlib.crc32(b"../ubuntu12_64/libcef.so"), rows)
        self.assertIn("ubuntu12_64/,-1;1000;0", rows)

    def test_a_changed_file_is_refused(self) -> None:
        (self.seed / "ubuntu12_64/icudtl.dat").write_text("data\n")
        image.check_installed(self.seed)
        (self.seed / "ubuntu12_64/icudtl.dat").write_text("DATA\n")
        self.refused("ubuntu12_64/icudtl.dat")
        (self.seed / "ubuntu12_64/icudtl.dat").write_text("longer data\n")
        self.refused("ubuntu12_64/icudtl.dat")

    def test_a_missing_file_directory_or_link_is_refused(self) -> None:
        (self.seed / "steamrt64/resources.pak").unlink()
        self.refused("steamrt64/resources.pak")
        (self.seed / "steamrt64/resources.pak").symlink_to("../elsewhere")
        self.refused("steamrt64/resources.pak")

    def test_a_directory_must_still_be_a_directory(self) -> None:
        write(self.seed / "ubuntu12_64/inner/file", "x")
        list_seed(self.seed)
        (self.seed / "ubuntu12_64/inner/file").unlink()
        (self.seed / "ubuntu12_64/inner").rmdir()
        self.refused("ubuntu12_64/inner")

    def test_the_list_must_carry_its_own_digest_and_format(self) -> None:
        self.listing.write_text(self.listing.read_text().replace("ubuntu12_64/,-1;1000", "ubuntu12_64/,-1;1001"))
        self.refused("own digest")
        self.listing.write_text("garbage\n")
        self.refused("own digest")
        text = self.listing.read_text()
        body = "".join(row + "\n" for row in text.splitlines()[:-3]) + "OSVER=-183\nVERSION=3\n"
        self.listing.write_text(body + f"SHA1={hashlib.sha1(body.encode()).hexdigest().upper()}\n")
        self.refused("unknown format")

    def test_the_rows_must_be_in_the_updaters_order(self) -> None:
        self.rewrite(lambda rows: rows[::-1])
        self.refused("out of order")

    def test_the_list_and_one_pinned_manifest_are_required(self) -> None:
        self.listing.unlink()
        self.refused("lacks the updater's list")
        write(self.seed / "package/steam_client_other.manifest", "x\n")
        self.refused("single pinned client manifest")

    def test_the_audit_runs_the_check(self) -> None:
        (self.seed / "ubuntu12_64/icudtl.dat").write_text("DATA\n")
        with self.assertRaisesRegex(RuntimeError, "differs from its list"):
            image.inventory(self.directory / "root", self.seed)


class ImageContract(unittest.TestCase):
    """What init, the session and the shutdown unit rely on."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.root = self.directory / "root"
        build_image(self.root, self.directory / "seed")

    def refused(self, message: str) -> None:
        with self.assertRaisesRegex(RuntimeError, message):
            image.check_contract(self.root)

    def test_the_contract_holds_for_the_real_overlay(self) -> None:
        image.check_contract(self.root)

    def test_the_input_rules_are_required(self) -> None:
        (self.root / "etc/udev/rules.d/70-uml-steam-input.rules").write_text("# nothing\n")
        self.refused("udev rules")

    def test_the_pointer_rule_is_required(self) -> None:
        rules = self.root / "etc/udev/rules.d/70-uml-vnc-tablet.rules"
        rules.write_text("# nothing\n")
        self.refused("makes the host's pointer a touchscreen")
        rules.unlink()
        self.refused("makes the host's pointer a touchscreen")

    def test_the_shutdown_unit_and_script_are_required(self) -> None:
        script = self.root / "usr/local/libexec/steam-shutdown"
        script.write_text("#!/bin/sh\nexit 0\n")
        self.refused("shutdown unit")
        script.write_text("#!/bin/sh\nsteam -shutdown\n")
        script.chmod(0o644)
        self.refused("shutdown unit")

    def test_every_listed_unit_must_be_enabled(self) -> None:
        (self.root / "etc/systemd/system/graphical.target.wants/steam-gaming.service").unlink()
        self.refused("does not enable steam-gaming.service")

    def test_the_data_layout_is_the_disk_policys_and_the_storage_stages(self) -> None:
        (self.root / "usr/share/uml-steam/data-layout").write_text("1\n")
        self.refused("disk policy")
        (self.root / "usr/share/uml-steam/data-layout").write_text("2\n")
        storage_path = self.root / STORAGE
        storage_path.write_text(storage_path.read_text().replace("DATA_LAYOUT = 2\n", "DATA_LAYOUT = 3\n"))
        self.refused("does not manage")

    def test_the_home_mode_is_named(self) -> None:
        (self.root / "usr/share/uml-steam/home-mode").write_text("move\n")
        self.refused("home mode")

    def test_the_seed_mount_point_is_empty(self) -> None:
        (self.root / "usr/share/uml-steam/seed/file").write_text("x")
        self.refused("seed's mount point")

    def test_each_user_var_subtree_has_a_mount_point(self) -> None:
        (self.root / "var/lib/dbus").rmdir()
        self.refused(r"/var/lib/dbus")

    def test_the_package_database_stays_in_the_image(self) -> None:
        (self.root / "var/lib/dpkg").symlink_to("/userdata/var/lib/dpkg")
        self.refused("package database")

    def test_the_home_skeleton_links_steam(self) -> None:
        (self.root / "usr/share/uml-steam/home-skel/uml/.steam/steam").unlink()
        self.refused("home skeleton")


class Overlay(unittest.TestCase):
    def test_the_input_rules_cover_uinput_and_hidraw_for_the_input_group(self) -> None:
        rules = (OVERLAY / "etc/udev/rules.d/70-uml-steam-input.rules").read_text()
        self.assertIn('KERNEL=="uinput"', rules)
        self.assertIn('SUBSYSTEM=="hidraw"', rules)
        self.assertEqual(rules.count('GROUP="input"'), 2)
        self.assertEqual(rules.count('MODE="0660"'), 2)

    def test_the_shutdown_unit_stops_before_the_session_and_outlasts_the_script(self) -> None:
        unit = (OVERLAY / "etc/systemd/system/steam-shutdown.service").read_text()
        self.assertIn("After=steam-gaming.service", unit)
        self.assertIn("RemainAfterExit=yes", unit)
        self.assertIn("ExecStop=/usr/local/libexec/steam-shutdown", unit)
        script = (OVERLAY / "usr/local/libexec/steam-shutdown").read_text()
        # 25 seconds for the request, up to 15 more (30 polls of half a second) for the process to leave.
        self.assertIn("timeout 25", script)
        self.assertIn("-lt 30", script)
        self.assertTrue(script.rstrip().endswith("exit 0"))
        timeout = int(unit.split("TimeoutStopSec=")[1].split()[0])
        self.assertGreater(timeout, 25 + 30 * 0.5)

    def test_the_enabled_units_are_the_overlays_or_systemds(self) -> None:
        units = [line.strip() for line in (ROOT / PRODUCER / "enabled-units.txt").read_text().splitlines()
                 if line.strip() and not line.startswith("#")]
        self.assertEqual(len(units), len(set(units)))
        for unit in units:
            if not unit.startswith("systemd-"):
                self.assertTrue((OVERLAY / "etc/systemd/system" / unit).is_file(), unit)

    def test_the_splash_shows_the_clients_need_to_be_online(self) -> None:
        line = "[2026-11-26 15:46:01] Error: Steam needs to be online to update. Check your connection."
        self.assertEqual(session_launcher.progress(line),
                         ("Steam needs to be online to update. Check your connection and restart.", None))
        self.assertEqual(session_launcher.progress("Update complete, launching Steam")[0],
                         "Steam is ready • starting Big Picture")

    def test_a_parked_pointer_is_moved_to_the_middle_and_another_is_left_alone(self) -> None:
        for pointer, expected in (((1279, 719), [(640, 360), ("closed",)]),
                                  ((300, 200), [("closed",)])):
            library, warps = fake_xlib(pointer)
            with self.subTest(pointer=pointer), mock.patch.object(ctypes, "CDLL", return_value=library):
                session_launcher.centre_parked_pointer()
            self.assertEqual(warps, expected)

    def test_a_missing_display_is_not_an_error(self) -> None:
        library, warps = fake_xlib((1279, 719), display=0)
        with mock.patch.object(ctypes, "CDLL", return_value=library):
            session_launcher.centre_parked_pointer()
        self.assertEqual(warps, [])

    def test_the_launcher_asks_for_the_pointer_only_after_big_picture_is_visible(self) -> None:
        source = (OVERLAY / LAUNCHER).read_text()
        loop = source[source.index("if not visible and big_picture_visible():"):]
        self.assertLess(loop.index("visible = True"), loop.index("centre_parked_pointer()"))
        self.assertIn("POINTER_SETTLE_SECONDS", loop)

    def test_the_hosts_tablet_is_classified_as_a_touchscreen(self) -> None:
        rules = (OVERLAY / "etc/udev/rules.d/70-uml-vnc-tablet.rules").read_text()
        for word in ('ATTRS{name}=="Darwin UML VNC Tablet"', 'ENV{ID_INPUT_MOUSE}=""',
                     'ENV{ID_INPUT_TOUCHSCREEN}="1"'):
            self.assertIn(word, rules)

    def test_the_place_for_the_gamepad_relay_is_documented(self) -> None:
        text = (ROOT / PRODUCER / "enabled-units.txt").read_text()
        self.assertIn("gamepad relay", text)
        self.assertIn("overlay/etc/systemd/system", text)

    def test_the_build_gives_the_overlay_to_root_not_to_the_checkouts_owner(self) -> None:
        build = (ROOT / PRODUCER / "build.sh").read_text()
        self.assertIn('cp -a --no-preserve=ownership "$here/overlay/." "$root/"', build)

    def test_the_splash_reads_the_installed_runtime_record(self) -> None:
        source = (ROOT / PRODUCER / "splash/screen.cpp").read_text()
        self.assertIn("/usr/share/uml-vulkan/guest-runtime.json", source)


class Lock(unittest.TestCase):
    def setUp(self) -> None:
        self.lock = lockfile.read_lock()

    def test_the_tracked_lock_is_valid_and_its_policy_digest_is_stable(self) -> None:
        digest = inputs.validate_lock(self.lock)
        self.assertRegex(digest, r"^[0-9a-f]{64}$")
        self.assertEqual(digest, inputs.validate_lock(dict(self.lock)))

    def test_the_lock_names_the_pinned_manifest_and_snapshot(self) -> None:
        self.assertEqual(tuple(self.lock), lockfile.LOCK_KEYS)
        manifest = inputs.client_manifest()
        self.assertEqual(manifest.version, self.lock["steam_client_version"])
        self.assertEqual(manifest.platform, self.lock["steam_platform"])
        self.assertEqual(lockfile.sha256_file(lockfile.CLIENT_MANIFEST), self.lock["steam_manifest_sha256"])
        lines = lockfile.snapshot_source_lines(self.lock)
        self.assertTrue(all("check-valid-until=no" in line for line in lines))
        self.assertTrue(any(self.lock["debian_security_snapshot"] in line for line in lines))

    def test_a_lock_that_does_not_describe_its_pins_is_refused(self) -> None:
        cases = {
            "another client version": {"steam_client_version": "1"},
            "another platform": {"steam_platform": "linuxarm64"},
            "another manifest checksum": {"steam_manifest_sha256": "00" * 32},
            "another product": {"debian_architecture": "arm64"},
            "a malformed snapshot": {"debian_snapshot": "latest"},
            "a channel the manifest name lacks": {"steam_channel": "beta"},
            "a runtime of another family": {"steam_runtime_snapshot": "4.0.1"},
            "a plain-text runtime source": {"steam_runtime_repository": "http://example.invalid/steamrt"},
            "other graphics sources": {"guest_graphics_sources_sha256": "00" * 32},
        }
        for name, change in cases.items():
            with self.subTest(name), self.assertRaises((RuntimeError, ValueError)):
                inputs.validate_lock({**self.lock, **change})

    def test_a_lock_with_other_keys_is_refused(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "keys differ"):
            inputs.validate_lock({**self.lock, "extra": 1})

    def test_package_names_must_be_plain_filenames(self) -> None:
        self.assertTrue(inputs.client_manifest().packages)
        text = '"steamrt64"\n{\n"version" "1"\n"p"\n{\n"file" "../escape.zip"\n"size" "1"\n"sha2" "%s"\n}\n}\n' % ("0" * 64)
        with self.assertRaisesRegex(RuntimeError, "unsafe Steam package name"):
            lockfile.ClientManifest(text)

    def test_the_payload_list_is_every_package_and_the_runtime(self) -> None:
        specs = inputs.payload_specs(Path("/inputs"), self.lock)
        manifest = inputs.client_manifest()
        self.assertEqual(len(specs), len(manifest.packages) + 1)
        for url, path, digest, size in specs:
            self.assertTrue(url.startswith("https://"))
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
            self.assertGreater(size, 0)
        self.assertEqual(specs[-1][3], self.lock["steam_runtime_size"])
        self.assertTrue(specs[-1][0].endswith(f"{self.lock['steam_runtime_snapshot']}/{lockfile.RUNTIME_TARBALL}"))

    def test_the_package_lists_are_plain_and_distinct(self) -> None:
        seen: set[str] = set()
        for name in ("base", "builder", "backports"):
            names = lockfile.package_list(name)
            self.assertTrue(names)
            self.assertFalse(seen & set(names), name)
            seen |= set(names)
        self.assertIn("gamescope", lockfile.package_list("backports"))

    def test_graphics_components_come_from_the_tracked_source_list(self) -> None:
        rows = inputs.graphics_rows()
        self.assertEqual(sorted(row["component"] for row in rows), sorted(inputs.GRAPHICS_COMPONENTS))
        for row in rows:
            self.assertRegex(row["base_commit"], r"^[0-9a-f]{40}$")
            self.assertTrue(row["repository"].startswith("https://"))


class Download(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_a_cached_payload_is_checked_and_a_missing_one_is_not_fetched_offline(self) -> None:
        path = self.directory / "payload"
        path.write_bytes(b"abc")
        digest = hashlib.sha256(b"abc").hexdigest()
        self.assertEqual(inputs.download("https://example.invalid/x", path, digest, size=3)["sha256"], digest)
        with self.assertRaisesRegex(RuntimeError, "checksum differs"):
            inputs.download("https://example.invalid/x", path, "00" * 32)
        with self.assertRaisesRegex(RuntimeError, "size differs"):
            inputs.download("https://example.invalid/x", path, digest, size=4)
        with self.assertRaisesRegex(RuntimeError, "missing"):
            inputs.download("https://example.invalid/x", self.directory / "absent", digest, fetch=False)

    def test_a_symlinked_payload_is_refused(self) -> None:
        target = self.directory / "target"
        target.write_bytes(b"x")
        (self.directory / "link").symlink_to(target)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            inputs.download("https://example.invalid/x", self.directory / "link", None)


class GraphicsSource(unittest.TestCase):
    """The shallow fetch of a pinned release tag, against a local repository."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch("builtins.print"))
        self.origin = self.directory / "origin"
        self.origin.mkdir()
        self.git("init", "-q", ".")
        (self.origin / "file").write_text("one\n")
        self.git("add", "file")
        self.git("commit", "-q", "-m", "one")
        self.git("tag", "-a", "v1", "-m", "release")
        self.row = {
            "component": "mesa", "repository": f"file://{self.origin}", "release_ref": "v1",
            "release_object": self.git("rev-parse", "refs/tags/v1"),
            "base_commit": self.git("rev-parse", "HEAD"), "base_tree": self.git("rev-parse", "HEAD^{tree}"),
        }

    def git(self, *arguments: str) -> str:
        # Fixture commits are made as the caller, like the replays under test.
        return subprocess.run(["git", *arguments], cwd=self.origin, check=True, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL,
                              env=patch_series.isolated_environment()).stdout.strip()

    def test_the_pinned_tag_is_fetched_and_verified(self) -> None:
        found = inputs.fetch_graphics_source(self.row, self.directory / "mesa")
        self.assertEqual(found["commit"], self.row["base_commit"])
        # A second call re-verifies what is there and fetches nothing.
        inputs.fetch_graphics_source({**self.row, "repository": "file:///nonexistent"}, self.directory / "mesa")

    def test_a_tag_that_names_other_objects_is_refused(self) -> None:
        for key in ("release_object", "base_commit", "base_tree"):
            with self.subTest(key=key), self.assertRaisesRegex(RuntimeError, "not the pinned source"):
                inputs.fetch_graphics_source({**self.row, key: "0" * 40}, self.directory / f"mesa-{key}")


class Assemble(unittest.TestCase):
    def test_a_package_is_extracted_with_modes_and_links(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            archive = base / "pkg.zip"
            with zipfile.ZipFile(archive, "w") as package:
                info = zipfile.ZipInfo("bin/tool")
                info.external_attr = 0o100755 << 16
                package.writestr(info, b"#!/bin/sh\n")
                link = zipfile.ZipInfo("bin/alias")
                link.external_attr = 0o120777 << 16
                package.writestr(link, "tool")
                package.writestr(zipfile.ZipInfo("data/"), b"")
            steam = base / "steam"
            steam.mkdir()
            assemble.extract_package(archive, steam)
            self.assertTrue(os.access(steam / "bin/tool", os.X_OK))
            self.assertEqual(os.readlink(steam / "bin/alias"), "tool")
            self.assertTrue((steam / "data").is_dir())

    def test_backslashes_in_a_package_are_path_separators(self) -> None:
        # Valve's packages name directories and links this way, and the client's
        # own updater reads them so.
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            archive = base / "pkg.zip"
            with zipfile.ZipFile(archive, "w") as package:
                library = zipfile.ZipInfo("ubuntu12_64/libcef.so")
                library.external_attr = 0o100755 << 16
                package.writestr(library, b"cef")
                link = zipfile.ZipInfo("steamrt64\\libcef.so")
                link.external_attr = 0o120777 << 16
                package.writestr(link, "../ubuntu12_64/libcef.so")
                nested = zipfile.ZipInfo("steamrt64\\locales\\af.pak")
                nested.external_attr = 0o120777 << 16
                package.writestr(nested, "../../ubuntu12_64/af.pak")
                directory_entry = zipfile.ZipInfo("steamui\\css\\")
                directory_entry.external_attr = (0o040755 << 16) | 0x10
                package.writestr(directory_entry, b"")
            steam = base / "steam"
            steam.mkdir()
            assemble.extract_package(archive, steam)
            self.assertEqual(os.readlink(steam / "steamrt64/libcef.so"), "../ubuntu12_64/libcef.so")
            self.assertEqual((steam / "steamrt64/libcef.so").read_bytes(), b"cef")
            self.assertTrue((steam / "steamrt64/locales/af.pak").is_symlink())
            self.assertTrue((steam / "steamui/css").is_dir())
            self.assertEqual(sorted(path.name for path in steam.iterdir()), ["steamrt64", "steamui", "ubuntu12_64"])

    def test_the_updaters_record_follows_each_member_and_the_last_package_wins(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            steam = base / "steam"
            steam.mkdir()
            entries: dict = {}
            for number, content in enumerate((b"first", b"second!")):
                archive = base / f"pkg{number}.zip"
                with zipfile.ZipFile(archive, "w") as package:
                    info = zipfile.ZipInfo("lib/a.so", (2026, 11, 25, 10, 30, 0))
                    info.external_attr = 0o100644 << 16
                    package.writestr(info, content)
                    link = zipfile.ZipInfo("lib\\a-link", (2026, 11, 25, 10, 30, 2))
                    link.external_attr = 0o120777 << 16
                    package.writestr(link, "a.so")
                    folder = zipfile.ZipInfo("css\\", (2026, 11, 25, 10, 30, 4))
                    folder.external_attr = (0o040755 << 16) | 0x10
                    package.writestr(folder, b"")
                assemble.extract_package(archive, steam, entries)
        stamp = calendar.timegm((2026, 11, 25, 10, 30, 0)) + 8 * 3600
        self.assertEqual(entries["lib/a.so"], (len(b"second!"), stamp, zlib.crc32(b"second!")))
        self.assertEqual(entries["lib/a-link"], (-2, stamp + 2, zlib.crc32(b"a.so")))
        self.assertEqual(entries["css/"], (-1, stamp + 4, 0))
        listing = assemble.installed_listing(entries).splitlines()
        self.assertEqual([row.split(",")[0] for row in listing[:3]], ["css/", "lib/a-link", "lib/a.so"])
        self.assertEqual(listing[3:5], ["OSVER=-184", "VERSION=3"])
        body = "".join(row + "\n" for row in listing[:5])
        self.assertEqual(listing[5], "SHA1=" + hashlib.sha1(body.encode()).hexdigest().upper())

    def test_the_seed_is_assembled_as_the_updater_leaves_it(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            inputs_root = base / "inputs"
            (inputs_root / "steam-packages").mkdir(parents=True)
            payloads = []
            stamp = (2026, 11, 25, 10, 30, 0)
            ibus = "steamrt64/pv-runtime/steam-runtime-steamrt/steamrt3c_platform_1/files/lib/x86_64-linux-gnu"
            for name, members in {
                    "a.zip": (("steamrt64/steam", b"\x7fELFclient", 0o100644),
                              ("ubuntu12_64/libcef.so", b"cef", 0o100644),
                              (f"{ibus}/libibus-1.0.so.5.0.1", b"ibus", 0o100644),
                              ("steamrt64\\libcef.so", b"../ubuntu12_64/libcef.so", 0o120777),
                              ("steamui\\css\\", b"", 0o040755)),
                    "b.zip": (("ubuntu12_64/libcef.so", b"newer cef", 0o100644),)}.items():
                archive = inputs_root / "steam-packages" / name
                with zipfile.ZipFile(archive, "w") as package:
                    for member, data, mode in members:
                        info = zipfile.ZipInfo(member, stamp)
                        info.external_attr = (mode << 16) | (0x10 if mode == 0o040755 else 0)
                        package.writestr(info, data)
                payloads.append({"file": str(archive), "sha256": lockfile.sha256_file(archive)})
            runtime = inputs_root / "steam-runtime.tar.xz"
            source = base / "runtime/steam-runtime-steamrt-amd64/steamrt/files/lib/x86_64-linux-gnu"
            write(source / "libibus-1.0.so.5.0.2", "tarball")
            with tarfile.open(runtime, "w:xz") as archive:
                archive.add(base / "runtime", arcname=".")
            (inputs_root / "inputs.json").write_text(json.dumps({
                "steam_channel": "", "steam_manifest_name": "steam_client_steamrt64", "payloads": payloads}))
            steam = base / "steam"
            assemble.assemble(inputs_root, steam)
            image.check_installed(steam)
            self.assertEqual((steam / "package/steam_client_steamrt64.manifest").read_bytes(),
                             lockfile.CLIENT_MANIFEST.read_bytes())
            self.assertEqual((steam / "ubuntu12_64/libcef.so").read_bytes(), b"newer cef")
            self.assertEqual((steam / "steamrt64/libcef.so").read_bytes(), b"newer cef")
            self.assertTrue(os.access(steam / "steamrt64/steam", os.X_OK))
            self.assertTrue((steam / ".steam-enable-steamrt64-client").is_file())
            self.assertFalse((steam / "package/beta").exists())
            # The client's own runtime provides the library, not the pinned tarball.
            shim = steam / "lib/x86_64-linux-gnu/libibus-1.0.so.5"
            self.assertEqual(shim.read_bytes(), b"ibus")
            rows = (steam / "package/steam_client_steamrt64.installed").read_text().splitlines()
            self.assertIn("ubuntu12_64/libcef.so,%d;%d;%d" % (
                len(b"newer cef"), calendar.timegm(stamp) + 8 * 3600, zlib.crc32(b"newer cef")), rows)
            self.assertFalse([row for row in rows if "steam-runtime-steamrt-amd64" in row])
            self.assertFalse([row for row in rows if "\\" in row])

    def test_a_package_the_manifest_no_longer_names_is_pruned(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            wanted = inputs.client_manifest().packages[0][0]
            write(root / "steam-packages" / wanted, "kept")
            write(root / "steam-packages" / "bins_steamrt_ubuntu12.zip.0000", "old")
            write(root / "steam-runtime.tar.xz", "elsewhere")
            self.assertEqual(inputs.prune_packages(root), ["bins_steamrt_ubuntu12.zip.0000"])
            self.assertEqual(sorted(path.name for path in (root / "steam-packages").iterdir()), [wanted])
            self.assertTrue((root / "steam-runtime.tar.xz").is_file())
            self.assertEqual(inputs.prune_packages(root / "nothing"), [])

    def test_a_package_path_cannot_leave_the_tree(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "pkg.zip"
            with zipfile.ZipFile(archive, "w") as package:
                package.writestr("../escape", b"x")
            with self.assertRaisesRegex(RuntimeError, "unsafe Steam package path"):
                assemble.extract_package(archive, Path(directory))


class Containment(unittest.TestCase):
    """The assembly runs as root on third-party archives: nothing may be written outside the seed."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.steam = self.directory / "steam"
        self.steam.mkdir()
        self.outside = self.directory / "outside"
        self.outside.mkdir()

    def zip(self, members) -> Path:
        archive = self.directory / "pkg.zip"
        with zipfile.ZipFile(archive, "w") as package:
            for name, data, mode in members:
                info = zipfile.ZipInfo(name)
                info.external_attr = (mode << 16) | (0x10 if mode == 0o040755 else 0)
                package.writestr(info, data)
        return archive

    def tar(self, members) -> Path:
        archive = self.directory / "runtime.tar"
        with tarfile.open(archive, "w") as runtime:
            for name, kind, data in members:
                info = tarfile.TarInfo(name)
                if kind == "file":
                    info.size, info.mode = len(data), 0o750
                    runtime.addfile(info, __import__("io").BytesIO(data))
                    continue
                info.type = {"dir": tarfile.DIRTYPE, "link": tarfile.SYMTYPE, "hard": tarfile.LNKTYPE}[kind]
                info.mode = 0o755
                if kind != "dir":
                    info.linkname = data
                runtime.addfile(info)
        return archive

    def nothing_outside(self) -> None:
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_a_member_is_not_written_through_a_link_that_leaves_the_seed(self) -> None:
        for target in (str(self.outside), "../outside", "../../outside/deeper"):
            for member in ("a/payload", "a\\payload", "a/b/payload", "a\\b\\payload"):
                with self.subTest(target=target, member=member):
                    (self.steam / "a").unlink(missing_ok=True)
                    archive = self.zip([("a", target, 0o120777), (member, b"x", 0o100644)])
                    with self.assertRaisesRegex(RuntimeError, r"payload would be written outside the seed"):
                        assemble.extract_package(archive, self.steam)
                    self.nothing_outside()

    def test_a_link_to_an_absolute_path_is_data_and_writes_nothing(self) -> None:
        archive = self.zip([("a", str(self.outside), 0o120777), ("b", "/nonexistent/anywhere", 0o120777)])
        assemble.extract_package(archive, self.steam)
        self.assertEqual(os.readlink(self.steam / "a"), str(self.outside))
        self.assertEqual(os.readlink(self.steam / "b"), "/nonexistent/anywhere")
        self.nothing_outside()

    def test_a_member_may_be_written_through_a_link_inside_the_seed(self) -> None:
        archive = self.zip([("real\\", b"", 0o040755), ("alias", "real", 0o120777),
                            ("alias/file", b"x", 0o100644), ("alias\\other", b"y", 0o100644)])
        assemble.extract_package(archive, self.steam)
        self.assertEqual((self.steam / "real/file").read_bytes(), b"x")
        self.assertEqual((self.steam / "real/other").read_bytes(), b"y")
        self.nothing_outside()

    def test_a_dot_entry_names_the_seed_and_writes_nothing(self) -> None:
        assemble.extract_package(self.zip([("./", b"", 0o040755), ("f", b"x", 0o100644)]), self.steam)
        self.assertEqual(sorted(path.name for path in self.steam.iterdir()), ["f"])

    def test_the_seed_root_must_not_be_a_link(self) -> None:
        linked = self.directory / "linked"
        linked.symlink_to(self.outside)
        with self.assertRaisesRegex(RuntimeError, "seed root is a link"):
            assemble.extract_package(self.zip([("f", b"x", 0o100644)]), linked)
        with self.assertRaisesRegex(RuntimeError, "seed root is a link"):
            assemble.extract_runtime(self.tar([("f", "file", b"x")]), linked)
        self.nothing_outside()

    def test_the_runtime_is_not_written_through_a_link_that_leaves_the_seed(self) -> None:
        for target in (str(self.outside), "../outside"):
            with self.subTest(target=target):
                (self.steam / "a").unlink(missing_ok=True)
                archive = self.tar([("a", "link", target), ("a/payload", "file", b"x")])
                with self.assertRaisesRegex(RuntimeError, r"a/payload would be written outside the seed"):
                    assemble.extract_runtime(archive, self.steam)
                self.nothing_outside()

    def test_a_runtime_member_is_not_written_through_a_link_of_the_same_name(self) -> None:
        secret = self.outside / "secret"
        write(secret, "original")
        (self.outside / "tree").mkdir()
        (self.outside / "tree").chmod(0o700)
        os.utime(self.outside / "tree", (1000, 1000))
        for members in (
                [("x", "link", str(secret)), ("x", "file", b"overwritten")],
                [("x", "link", str(secret)), ("x", "hard", "elsewhere")],
                [("elsewhere", "file", b"e"), ("x", "link", str(secret)), ("x", "hard", "elsewhere")],
                [("x", "link", str(self.outside / "tree")), ("x", "dir", b"")]):
            with self.subTest(members=members):
                (self.steam / "x").unlink(missing_ok=True)
                with self.assertRaisesRegex(RuntimeError, r"x would be written through a link"):
                    assemble.extract_runtime(self.tar(members), self.steam)
                self.assertEqual(secret.read_bytes(), b"original")
                status = (self.outside / "tree").stat()
                self.assertEqual((status.st_mode & 0o7777, status.st_mtime), (0o700, 1000))
                self.assertEqual(sorted(path.name for path in self.outside.iterdir()), ["secret", "tree"])

    def test_a_link_replaces_a_link_of_the_same_name_in_the_runtime(self) -> None:
        assemble.extract_runtime(self.tar([("x", "link", "one"), ("x", "link", "two")]), self.steam)
        self.assertEqual(os.readlink(self.steam / "x"), "two")

    def test_a_package_file_replaces_a_link_of_the_same_name_and_writes_nothing_through_it(self) -> None:
        secret = self.outside / "secret"
        write(secret, "original")
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # zipfile warns about the repeated name, which is the point
            archive = self.zip([("x", str(secret), 0o120777), ("x", b"replacement", 0o100644)])
        assemble.extract_package(archive, self.steam)
        self.assertFalse((self.steam / "x").is_symlink())
        self.assertEqual((self.steam / "x").read_bytes(), b"replacement")
        self.assertEqual(secret.read_bytes(), b"original")

    def test_the_runtime_keeps_its_modes_and_its_links(self) -> None:
        archive = self.tar([(".", "dir", b""), ("real", "dir", b""), ("alias", "link", "real"),
                            ("alias/file", "file", b"x"), ("abs", "link", str(self.outside)),
                            ("copy", "hard", "real/file"), ("solo", "file", b"s")])
        assemble.extract_runtime(archive, self.steam)
        self.assertEqual((self.steam / "real/file").read_bytes(), b"x")
        self.assertEqual((self.steam / "solo").stat().st_mode & 0o7777, 0o750)
        self.assertEqual(os.readlink(self.steam / "abs"), str(self.outside))
        self.assertEqual((self.steam / "copy").stat().st_ino, (self.steam / "real/file").stat().st_ino)
        self.nothing_outside()

    def test_the_runtime_refuses_names_and_hard_links_that_leave_the_seed(self) -> None:
        for members, message in (
                ([("/absolute", "file", b"x")], "unsafe path /absolute"),
                ([("../escape", "file", b"x")], "unsafe path ../escape"),
                ([("a/../../escape", "file", b"x")], "unsafe path"),
                ([("hard", "hard", str(self.outside / "secret"))], "unsafe path"),
                ([("hard", "hard", "../outside/secret")], "unsafe path"),
                ([("a", "link", str(self.outside)), ("hard", "hard", "a/secret")], "links outside the seed")):
            with self.subTest(members=members):
                (self.steam / "a").unlink(missing_ok=True)
                write(self.outside / "secret", "s")
                with self.assertRaisesRegex(RuntimeError, message):
                    assemble.extract_runtime(self.tar(members), self.steam)
                self.assertEqual([path.name for path in self.outside.iterdir()], ["secret"])
                (self.outside / "secret").unlink()
                self.assertFalse(list(self.steam.glob("escape")))

    def test_a_package_that_makes_a_written_name_a_link_out_of_the_seed_is_refused(self) -> None:
        inputs_root = self.directory / "inputs"
        (inputs_root / "steam-packages").mkdir(parents=True)
        ibus = "steamrt64/pv-runtime/steam-runtime-steamrt/p/files/lib/x86_64-linux-gnu/libibus-1.0.so.5.0.1"
        for name in ("package", ".steam-enable-steamrt64-client", "compatibilitytools.d", "lib"):
            with self.subTest(name=name):
                archive = inputs_root / "steam-packages" / "a.zip"
                with zipfile.ZipFile(archive, "w") as package:
                    for member, data, mode in (("steamrt64/steam", b"\x7fELFx", 0o100755), (ibus, b"i", 0o100644),
                                               (name, "../outside/" + name, 0o120777)):
                        info = zipfile.ZipInfo(member)
                        info.external_attr = mode << 16
                        package.writestr(info, data)
                runtime = inputs_root / "steam-runtime.tar.xz"
                with tarfile.open(runtime, "w:xz"):
                    pass
                (inputs_root / "inputs.json").write_text(json.dumps({
                    "steam_channel": "", "steam_manifest_name": "steam_client_steamrt64",
                    "payloads": [{"file": str(archive), "sha256": lockfile.sha256_file(archive)}]}))
                steam = self.directory / f"seed-{name.strip('.')}"
                with self.assertRaisesRegex(RuntimeError, "resolves outside the seed"):
                    assemble.assemble(inputs_root, steam)
                self.nothing_outside()


class Licences(unittest.TestCase):
    def test_licence_names_come_from_the_machine_readable_header(self) -> None:
        text = "Format: x\n\nFiles: *\nLicense: GPL-2+ or MIT\n\nLicense: BSD-3-clause\n Text.\n"
        self.assertEqual(licences.licence_names(text), ["BSD-3-clause", "GPL-2+", "MIT"])
        self.assertEqual(licences.licence_names("no header"), [])

    def test_the_inventory_lists_packages_the_image_and_the_seed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write(root / "var/lib/dpkg/status",
                  "Package: bash\nStatus: install ok installed\nVersion: 5.2\n\n"
                  "Package: gone\nStatus: deinstall ok config-files\nVersion: 1\n")
            write(root / "usr/share/doc/bash/copyright", "License: GPL-3+\n")
            rows = licences.inventory(root, "1792618285")
        self.assertEqual(rows[0], ("bash", "5.2", "GPL-3+"))
        self.assertNotIn("gone", [row[0] for row in rows])
        self.assertEqual(rows[-1], ("steam-client-seed", "1792618285", "proprietary"))


class Launcher(unittest.TestCase):
    def test_command_line_matches_the_appliance_contract(self) -> None:
        argv = boot.command(Path("/emulator"), Path("/new-root.erofs"), Path("/data.img"),
                            "8G", "graphical.target", ["--video"], Path("/seed.erofs"))
        self.assertIn("--execution-engine=gadgets", argv)
        self.assertIn("--audio", argv)
        self.assertIn("ubd0rc=/new-root.erofs", argv)
        self.assertIn("ubd1=/data.img", argv)
        self.assertIn("ubd2rc=/seed.erofs", argv)
        self.assertLess(argv.index("ubd1=/data.img"), argv.index("ubd2rc=/seed.erofs"))
        self.assertIn("init=/usr/local/libexec/kernarium-init", argv)
        self.assertIn("ro", argv)
        self.assertIn("--video", argv)

    def test_storage_and_engine_arguments_are_refused(self) -> None:
        for argument in ("ubd1=/other.img", "ubd2rc=/other.erofs", "root=/dev/ubda", "init=/bin/sh",
                         "--execution-engine=jit", "mem=1G"):
            with self.subTest(argument=argument), self.assertRaisesRegex(ValueError, "launcher controls"):
                boot.command(Path("/emulator"), Path("/root.erofs"), Path("/data.img"),
                             "8G", "graphical.target", [argument], Path("/seed.erofs"))

    def test_the_seed_is_a_required_option(self) -> None:
        self.assertTrue(any(action.required and "--seed" in action.option_strings
                            for action in boot.parser()._actions))


class Provenance(unittest.TestCase):
    def test_the_producer_sources_the_runtime_and_the_seed_are_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            prepared = base / "inputs"
            prepared.mkdir()
            (prepared / "inputs.json").write_text(json.dumps(
                {"steam_channel": "", "steam_platform": "steamrt64", "steam_manifest_name": "steam_client_steamrt64",
                 "payloads": [{"url": "https://example.invalid/pkg.zip", "file": str(prepared / "steam-packages/pkg.zip"),
                               "sha256": "11" * 32}],
                 "graphics_sources": [{"component": "mesa", "directory": str(prepared / "graphics-sources/mesa"),
                                       "commit": "22" * 20}]}))
            root = base / "root"
            metadata = root / installer.METADATA.lstrip("/")
            metadata.parent.mkdir(parents=True)
            metadata.write_text(json.dumps({"mesa": {"patched_tree": "0" * 40}}))
            seed = base / "seed"
            for relative in ("steamrt64/steam", "steamrt64/steamwebhelper", "package/steam_client_steamrt64.manifest"):
                write(seed / relative, "seed")
            receipt = base / "receipt.json"
            receipt.write_text("{}")
            output = base / "provenance.json"
            with mock.patch.object(sys, "argv", [
                    "provenance.py", "--inputs", str(prepared), "--root", str(root), "--seed", str(seed),
                    "--graphics-receipt", str(receipt), "--home-mode", "overlay", "--output", str(output)]):
                record.main()
            recorded = json.loads(output.read_text())
        self.assertEqual(recorded["vulkan_runtime"]["mesa"]["patched_tree"], "0" * 40)
        self.assertEqual(recorded["vulkan_runtime_receipt_sha256"], hashlib.sha256(b"{}").hexdigest())
        self.assertEqual(recorded["home_mode"], "overlay")
        self.assertEqual(recorded["payloads"], [{"url": "https://example.invalid/pkg.zip", "file": "pkg.zip",
                                                 "sha256": "11" * 32}])
        self.assertEqual(recorded["graphics_sources"], [{"component": "mesa", "commit": "22" * 20}])
        self.assertEqual(set(recorded["steam_seed"]), {"client", "webhelper", "installed_manifest"})
        self.assertIn("tools/rootfs/producer.sh", recorded["producer_sources"])
        self.assertIn(f"{PRODUCER}/build.sh", recorded["producer_sources"])
        self.assertNotIn(f"{PRODUCER}/README.md", recorded["producer_sources"])
        sources = set(recorded["producer_sources"]) - {"tools/rootfs/producer.sh"}
        self.assertTrue(all(path.startswith(f"{PRODUCER}/") for path in sources))
        for relative in (f"overlay/{LAUNCHER}", "overlay/usr/local/libexec/kernarium-init", "splash/screen.cpp"):
            self.assertIn(f"{PRODUCER}/{relative}", sources)


class StorageStage(unittest.TestCase):
    """The stage that mounts the data disk, the seed and Steam's overlay, with commands recorded."""

    def setUp(self) -> None:
        self.directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = self.directory / "userdata"
        self.data.mkdir()
        self.commands: list[tuple[str, ...]] = []
        self.unmountable = ""

        def run(*arguments: str, timeout: int = 120) -> None:
            self.commands.append(arguments)
            if self.unmountable and any(self.unmountable in argument for argument in arguments):
                raise subprocess.CalledProcessError(32, arguments)

        self.enterContext(mock.patch.object(storage, "run", run))
        self.enterContext(mock.patch.object(storage.os, "chown", lambda *a, **k: None))

    def test_the_layout_is_the_disk_policys(self) -> None:
        policy = json.loads((ROOT / PRODUCER / "metadata/disk-policy.json").read_text())
        self.assertEqual(storage.DATA_LAYOUT, policy["data_layout"])

    def test_a_new_disk_records_the_layout(self) -> None:
        self.assertEqual(storage.settle_layout(self.data), 0)
        self.assertEqual((self.data / ".layout").read_text(), f"{storage.DATA_LAYOUT}\n")
        self.assertEqual(storage.settle_layout(self.data), storage.DATA_LAYOUT)

    def test_a_prototype_disk_is_taken_over_without_moving_anything(self) -> None:
        (self.data / "home/uml").mkdir(parents=True)
        (self.data / "var/lib").mkdir(parents=True)
        self.assertEqual(storage.settle_layout(self.data), 1)
        self.assertEqual((self.data / ".layout").read_text(), f"{storage.DATA_LAYOUT}\n")
        self.assertTrue((self.data / "home/uml").is_dir())
        self.assertTrue((self.data / "var/lib").is_dir())

    def test_a_disk_of_a_newer_layout_is_refused_untouched(self) -> None:
        (self.data / ".layout").write_text(f"{storage.DATA_LAYOUT + 1}\n")
        with self.assertRaisesRegex(RuntimeError, "newer version"):
            storage.settle_layout(self.data)
        self.assertEqual((self.data / ".layout").read_text(), f"{storage.DATA_LAYOUT + 1}\n")

    def test_an_unreadable_layout_record_is_refused(self) -> None:
        (self.data / ".layout").write_text("two\n")
        with self.assertRaisesRegex(RuntimeError, "unreadable"):
            storage.settle_layout(self.data)

    def test_only_the_user_subtrees_of_var_are_bound(self) -> None:
        var = self.directory / "var"
        for name in storage.USER_VAR:
            (var / name).mkdir(parents=True)
        (var / "lib/dpkg").mkdir(parents=True)
        (var / "lib/dpkg/status").write_text("x")
        (var / "cache").rmdir()
        (var / "cache").symlink_to(var / "log")
        with mock.patch.object(storage.subprocess, "run") as copy:
            bound = storage.bind_user_var(self.data, var)
        self.assertNotIn("cache", bound, "a link in the image is not bound")
        self.assertEqual(set(bound), set(storage.USER_VAR) - {"cache"})
        self.assertEqual(len(copy.call_args_list), len(bound), "each new subtree is seeded from the image")
        self.assertEqual(len(self.commands), len(bound))
        self.assertTrue(all(command[:2] == ("mount", "--bind") for command in self.commands))
        self.assertFalse(any("dpkg" in " ".join(command) for command in self.commands))

    def test_a_subtree_already_on_the_disk_is_not_seeded_again(self) -> None:
        var = self.directory / "var"
        (var / "log").mkdir(parents=True)
        (self.data / "var/log").mkdir(parents=True)
        with mock.patch.object(storage.subprocess, "run") as copy:
            self.assertEqual(storage.bind_user_var(self.data, var), ["log"])
        copy.assert_not_called()

    def test_the_overlay_stacks_the_data_disk_on_the_seed(self) -> None:
        steam = self.directory / "steam"
        storage.mount_steam_overlay(self.data, steam)
        (command,) = self.commands
        self.assertEqual(command[:5], ("mount", "-t", "overlay", "overlay", "-o"))
        options = command[5]
        self.assertIn(f"lowerdir={storage.SEED_MOUNT}", options)
        self.assertIn(f"upperdir={self.data}/steam/upper", options)
        self.assertIn(f"workdir={self.data}/steam/work", options)
        self.assertIn("redirect_dir=on", options)
        self.assertEqual(command[6], str(steam))
        self.assertEqual(oct((self.data / "steam/work").stat().st_mode & 0o777), "0o700")

    def test_the_overlay_falls_back_to_the_plain_form(self) -> None:
        self.unmountable = "redirect_dir=on"
        storage.mount_steam_overlay(self.data, self.directory / "steam")
        self.assertEqual(len(self.commands), 2)
        self.assertNotIn("redirect_dir", self.commands[1][5])

    def test_an_overlay_that_cannot_be_mounted_is_an_error(self) -> None:
        self.unmountable = "lowerdir"
        with self.assertRaisesRegex(RuntimeError, "overlay"):
            storage.mount_steam_overlay(self.data, self.directory / "steam")

    def test_the_home_mode_is_read_from_the_image(self) -> None:
        with mock.patch.object(storage, "IMAGE", self.directory):
            (self.directory / "home-mode").write_text("copy\n")
            self.assertEqual(storage.home_mode(), "copy")
            (self.directory / "home-mode").write_text("symlink\n")
            with self.assertRaisesRegex(RuntimeError, "home mode"):
                storage.home_mode()

    def test_a_tree_is_seeded_once_and_keeps_its_modes(self) -> None:
        source = self.directory / "skel"
        (source / "dir").mkdir(parents=True)
        (source / "dir/file").write_text("x")
        (source / "dir/file").chmod(0o750)
        (source / "link").symlink_to("dir/file")
        destination = self.directory / "home"
        with mock.patch.object(storage, "STATUS", self.directory / "status"):
            storage.seed_tree(source, destination, "caption")
            (destination / "dir/file").write_text("changed")
            storage.seed_tree(source, destination, "caption")
        self.assertEqual((destination / "dir/file").read_text(), "changed", "an existing home is never overwritten")
        self.assertEqual(os.readlink(destination / "link"), "dir/file")
        self.assertEqual((destination / "dir/file").stat().st_mode & 0o777, 0o750)
        self.assertEqual([path.name for path in self.directory.iterdir() if path.name.startswith(".")], [])


if __name__ == "__main__":
    unittest.main()
