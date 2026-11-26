#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the Deckarium roots' preparation script against stub tools.

The stubs stand in for sudo, mmdebstrap, tar's compressor, chroot and the
chroot runner, so the script's own logic runs on a synthetic root: how the
builder root gets the host's resolver, what its archive holds afterwards, and
when the base root is rebuilt.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "tools/rootfs/steam-x86_64/prepare-base.sh"
POLICY = "a" * 64
IMAGE_LINK = "../run/systemd/resolve/stub-resolv.conf"
HOST_NAMESERVER = "nameserver 192.0.2.53"
SOURCES = ["deb [check-valid-until=no] http://snapshot.test/debian/ trixie main",
           "deb [check-valid-until=no] http://snapshot.test/debian-security/ trixie-security main",
           "deb [check-valid-until=no] http://snapshot.test/debian/ trixie-backports main"]
# What the base root must provide, as the script's own check lists it.
COMMANDS = ("agetty blkid e2fsck getent ldconfig ldd locale-gen mkfs.ext4 mount mountpoint passwd pgrep "
            "python3 runuser sudo systemctl timeout udevadm useradd usermod").split()

STUBS = {
    "sudo": """#!/bin/sh
[ "$1" = -n ] && shift
exec "$@"
""",
    # The compressor is not what is under test: the archive stays a plain tar.
    "tar": """#!/bin/sh
for argument; do
  shift
  [ "$argument" = --zstd ] || set -- "$@" "$argument"
done
exec "$REAL_TAR" "$@"
""",
    "mmdebstrap": """#!/bin/sh
for argument; do printf 'arg:%s\\n' "$argument"; done >> "$STUB_LOG"
while [ "$1" != trixie ]; do shift; done
target=$2
mkdir -p "$target/etc" "$target/usr/bin" "$target/usr/sbin" "$target/proc" "$target/dev"
for name in $STUB_COMMANDS; do
  [ "$name" = "$STUB_OMIT" ] && continue
  : > "$target/usr/sbin/$name"
  chmod +x "$target/usr/sbin/$name"
done
case "$STUB_RESOLV" in
dangling) ln -s ../run/systemd/resolve/stub-resolv.conf "$target/etc/resolv.conf" ;;
file) echo 'nameserver 192.0.2.7' > "$target/etc/resolv.conf" ;;
esac
""",
    "chroot": """#!/bin/sh
shift
case "$*" in
"dpkg --audit"|"dpkg --print-foreign-architectures"|"apt-get clean") ;;
dpkg-query*) printf 'pkg\\t1\\n' ;;
*) echo "unexpected chroot: $*" >&2; exit 99 ;;
esac
""",
}
# The chroot runner records what the root's resolver is while a command runs in it.
RUN_IN_ROOT = """#!/bin/sh
root=$1
shift
if [ -L "$root/etc/resolv.conf" ]; then
  kind=link
elif [ -f "$root/etc/resolv.conf" ]; then
  kind="file:$(head -n 1 "$root/etc/resolv.conf")"
else
  kind=absent
fi
echo "run $kind: $*" >> "$STUB_LOG"
if [ -n "$STUB_FAIL" ]; then
  case "$*" in *"$STUB_FAIL"*) exit 100 ;; esac
fi
"""


def write_executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class PrepareBase(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        work = Path(self.directory.name)
        self.kit = work / "kit"
        self.bin = work / "bin"
        self.inputs = work / "inputs"
        self.log = work / "stub.log"
        for path in (self.kit, self.bin, self.inputs):
            path.mkdir()
        shutil.copy(SCRIPT, self.kit / SCRIPT.name)
        write_executable(self.kit / "run-in-root.sh", RUN_IN_ROOT)
        for name, text in STUBS.items():
            write_executable(self.bin / name, text)
        (self.inputs / "base.list").write_text("systemd-sysv\nsudo\n")
        (self.inputs / "builder.list").write_text("cmake\nninja-build\n")
        (self.inputs / "debian-sources.list").write_text("\n".join(SOURCES) + "\n")
        self.resolver = work / "host-resolv.conf"
        self.resolver.write_text(f"{HOST_NAMESERVER}\n")
        self.log.write_text("")

    def run_script(self, *, resolv: str = "dangling", policy: str = POLICY, fail: str = "",
                   omit: str = "") -> subprocess.CompletedProcess:
        environment = dict(os.environ)
        environment.update(
            PATH=f"{self.bin}{os.pathsep}{environment['PATH']}", REAL_TAR=shutil.which("tar") or "tar",
            STUB_LOG=str(self.log), STUB_RESOLV=resolv, STUB_FAIL=fail, STUB_OMIT=omit,
            STUB_COMMANDS=" ".join(COMMANDS))
        return subprocess.run(["bash", str(self.kit / SCRIPT.name), str(self.inputs), policy, str(self.resolver)],
                              env=environment, capture_output=True, text=True, timeout=60)

    def log_lines(self) -> list[str]:
        return self.log.read_text().splitlines()

    def member(self, archive: str, name: str) -> tarfile.TarInfo | None:
        with tarfile.open(self.inputs / archive) as tar:
            names = {os.path.normpath(entry.name): entry for entry in tar.getmembers()}
        return names.get(name)

    def content(self, archive: str, name: str) -> str:
        with tarfile.open(self.inputs / archive) as tar:
            for entry in tar.getmembers():
                if os.path.normpath(entry.name) == name:
                    extracted = tar.extractfile(entry)
                    assert extracted is not None
                    return extracted.read().decode()
        raise AssertionError(f"{name} is not in {archive}")

    def test_a_dangling_resolver_link_gives_way_to_the_hosts_and_comes_back(self) -> None:
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        runs = [line for line in self.log_lines() if line.startswith("run ")]
        self.assertEqual(len(runs), 2, runs)
        for line in runs:
            self.assertTrue(line.startswith(f"run file:{HOST_NAMESERVER}: env "), line)
        for archive in ("base.tar.zst", "builder.tar.zst"):
            entry = self.member(archive, "etc/resolv.conf")
            self.assertIsNotNone(entry, archive)
            assert entry is not None
            self.assertTrue(entry.issym(), archive)
            self.assertEqual(entry.linkname, IMAGE_LINK, archive)
            self.assertIsNone(self.member(archive, "etc/resolv.conf.image"), archive)
        self.assertIsNone(self.member("builder.tar.zst", "usr/sbin/policy-rc.d"))
        self.assertEqual((self.inputs / ".roots-policy").read_text().strip(), POLICY)
        self.assertEqual(sorted(path.name for path in self.inputs.glob("*-root")), [])

    def test_a_resolver_file_of_the_image_is_put_back(self) -> None:
        result = self.run_script(resolv="file")
        self.assertEqual(result.returncode, 0, result.stderr)
        entry = self.member("builder.tar.zst", "etc/resolv.conf")
        assert entry is not None
        self.assertTrue(entry.isreg())
        self.assertEqual(self.content("builder.tar.zst", "etc/resolv.conf"), "nameserver 192.0.2.7\n")
        self.assertIsNone(self.member("builder.tar.zst", "etc/resolv.conf.image"))

    def test_a_root_without_a_resolver_gets_none(self) -> None:
        result = self.run_script(resolv="none")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIsNone(self.member("builder.tar.zst", "etc/resolv.conf"))
        self.assertIsNone(self.member("builder.tar.zst", "etc/resolv.conf.image"))

    def test_a_host_without_a_nameserver_stops_before_anything_is_built(self) -> None:
        self.resolver.write_text("# nothing\n")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("nameserver", result.stderr)
        self.assertEqual(self.log_lines(), [])
        self.assertFalse((self.inputs / "base.tar.zst").exists())

    def test_each_source_line_is_one_argument_of_the_base_build(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        arguments = [line[len("arg:"):] for line in self.log_lines() if line.startswith("arg:")]
        self.assertEqual(arguments[-3:], SOURCES)
        self.assertIn("--include=systemd-sysv,sudo", arguments)

    def test_a_failed_builder_keeps_the_base_for_the_next_run(self) -> None:
        result = self.run_script(fail="apt-get install")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue((self.inputs / "base.tar.zst").is_file())
        self.assertEqual((self.inputs / ".base-policy").read_text().strip(), POLICY)
        self.assertFalse((self.inputs / "builder.tar.zst").exists())
        self.assertFalse((self.inputs / ".roots-policy").exists())
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.log_lines().count("arg:trixie"), 1)
        self.assertTrue((self.inputs / "builder.tar.zst").is_file())

    def test_a_base_of_another_policy_is_rebuilt(self) -> None:
        self.assertNotEqual(self.run_script(fail="apt-get update").returncode, 0)
        self.assertEqual(self.run_script(policy="b" * 64).returncode, 0)
        self.assertEqual(self.log_lines().count("arg:trixie"), 2)
        self.assertEqual((self.inputs / ".base-policy").read_text().strip(), "b" * 64)

    def test_a_base_that_lacks_a_command_the_image_needs_is_refused(self) -> None:
        result = self.run_script(omit="useradd")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("useradd", result.stderr)
        self.assertFalse((self.inputs / "base.tar.zst").exists())
        self.assertFalse((self.inputs / ".base-policy").exists())

    def test_a_prepared_pair_is_reused_for_its_policy_only(self) -> None:
        self.assertEqual(self.run_script().returncode, 0)
        self.log.write_text("")
        self.assertEqual(self.run_script().returncode, 0)
        self.assertEqual(self.log_lines(), [])
        result = self.run_script(policy="c" * 64)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("another lock", result.stderr)


if __name__ == "__main__":
    unittest.main()
