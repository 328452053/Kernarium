#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Qualify the boot of an Android guest: its first home activity and its 32-bit zygote.

Two behaviours of the release (route p0007 of android/lineage-24/patches, and p0037 for init):

- A user with no lockscreen credential gets the launcher as its first home activity: the fallback home that
  stands in while the user is locked never starts, and a fresh data disk still lands in the set-up wizard. A
  user with a credential keeps the fallback home until the credential is entered.
- The secondary zygote of zygote64_32 starts when a package needs the 32-bit ABI: no 32-bit zygote runs, and no
  32-bit WebView relro process is forked, at a boot with no such package; the first 32-bit application that is
  installed afterwards launches without a restart of Android, and a boot with one installed starts the zygote.

The runner boots the release on a fresh data disk with the macOS launcher (tools/boot_android.py), without the
helper that skips the wizard, and reads what Android's own event log and `ps` say:

- the first boot: the wizard resumes, the fallback home never does, no zygote of the 32-bit ABI runs, init holds
  it (sys.zygote_secondary.on_demand), the log has no WebView relro error and no illegal instruction;
- the 32-bit probe application of getdents_probe_apk.py installs and reports from a 32-bit process, and
  system_server is the process it was before;
- the boot after that, with the 32-bit package installed: the 32-bit zygote runs and the probe still reports,
  and the launcher is the first home activity (the wizard is disabled by the runner);
- the boot with a PIN set: the user is locked, the fallback home runs and the launcher does not until the
  credential is verified; and the boot after the PIN is cleared has no fallback home again.

Every wait has a deadline. The guest's launcher is stopped through its own process on any exit, and the guest is
reached through the shared adb server, always named with `-s`. The 32-bit library needs `--clang` and `--lld`
(default: those on PATH).
usage: run_android_boot_home.py --emulator uml-darwin-android17 [--release DIR] [--engine gadgets|jit]
"""

from __future__ import annotations
# Standalone runners must not leave source-adjacent bytecode caches.
__import__("sys").dont_write_bytecode = True

import argparse
import importlib.util
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2]
sys.path.insert(0, str(REPOSITORY / "tests" / "integration" / "support"))
sys.path.insert(0, str(HERE))
import slot_ports  # noqa: E402

SPEC = importlib.util.spec_from_file_location("run_android_getdents", HERE / "run_android_getdents.py")
assert SPEC is not None and SPEC.loader is not None
getdents = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = getdents  # dataclasses resolve their annotations through sys.modules
SPEC.loader.exec_module(getdents)
orient = getdents.orient
boot_android = orient.boot_android
probe = getdents.probe
Failure = getdents.Failure
Report = getdents.Report

DEFAULT_ADB_PORT = 5591
SETTLE_SECONDS = 20
#: The package manager writes a user's package restrictions (the disabled wizard) up to 10 s after the change, and
#: an `adb reboot` does not flush it.
PACKAGE_WRITE_SECONDS = 15
WIZARD_PACKAGE = "org.lineageos.setupwizard"
FALLBACK_HOME = "com.android.settings/.FallbackHome"
PIN = "2468"
#: A WebView relro error: the loader's own error lines of a relro process that could not make its file, or that
#: could not be started or heard from, and the update service's timeout.
RELRO_ERRORS = re.compile(
    r"WebViewLibraryLoader.*(can't create relro|failed to create relro|error starting relro|Cannot reach"
    r" WebViewUpdateService)|Timed out waiting for relro creation")
ILLEGAL = re.compile(r"SIGILL|illegal instruction", re.IGNORECASE)


class Guest(getdents.Serial):
    """A guest of this runner: the launcher's process, its log and its adb serial."""

    def __init__(self, adb: str, serial: str, process: subprocess.Popen, log: pathlib.Path) -> None:
        super().__init__(adb, serial)
        self.process = process
        self.log = log

    def alive(self) -> None:
        if self.process.poll() is not None:
            raise Failure(f"the guest exited with status {self.process.returncode}:\n"
                          + self.log.read_text(errors="replace")[-3000:])

    def prop(self, name: str) -> str:
        return self.shell(f"getprop {name}").strip()

    def events(self) -> str:
        return self.shell("logcat -b events -d -v monotonic", timeout=90)

    def log_text(self) -> str:
        return self.shell("logcat -b main,system,crash -d -v monotonic", timeout=90)

    def processes(self) -> list[str]:
        """The zygote processes: 'zygote64' is the 64-bit one, 'zygote' the secondary."""
        names = [line.split(None, 2) for line in self.shell("ps -A -o PID,NAME,ARGS").splitlines()]
        return sorted(parts[1] for parts in names if len(parts) >= 2 and parts[1] in ("zygote", "zygote64"))

    def boot_id(self) -> str:
        return self.shell("cat /proc/sys/kernel/random/boot_id").strip()


def resumed(events: str) -> list[tuple[float, str]]:
    """The activities that were resumed, in order, with their time in seconds since the guest's boot."""
    result = []
    for line in events.splitlines():
        match = re.match(r"\s*(\d+\.\d+)\s+\d+\s+\d+\s+I\s+wm_set_resumed_activity:\s*\[\d+,([^,\]]+)", line)
        if match:
            result.append((float(match.group(1)), match.group(2)))
    return result


def launcher_resumed(events: str) -> bool:
    return any("Launcher" in component for _, component in resumed(events))


def start_guest(options: argparse.Namespace, adb: str, private: pathlib.Path) -> Guest:
    """Boots the release on a fresh data disk (no helper skips the wizard) and waits for sys.boot_completed."""
    private.mkdir(parents=True, exist_ok=True)
    instance = private / "instance"
    boot_options = boot_android.parse_arguments([
        *(["--release", str(options.release)] if options.release else []),
        *(["--emulator", str(options.emulator)] if options.emulator else []),
        "--instance", str(instance),
        "--adb-port", str(options.adb_port),
        "--cpus", str(options.cpus),
        "--memory", options.memory,
        "--display", "offscreen",
        "--audio-output", "null",
        "--engine", options.engine,
    ])
    emulator = boot_android.resolve_executable(boot_options.emulator)
    release = boot_android.release_path(boot_options.release)
    identity = boot_android.android_instance.read_release(release)
    decision = boot_android.plan_start(boot_options, identity, instance)
    boot_android.android_instance.apply(instance, identity, decision)
    command = boot_android.emulator_command(
        boot_options, release, instance / boot_android.android_instance.DATA_DISK, emulator,
        boot_android.data_capacity(boot_options, identity))
    log = private / "emulator.log"
    with log.open("wb") as stream:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                   start_new_session=True, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    serial = f"127.0.0.1:{options.adb_port}"
    try:
        boot_android.wait_for_adb(adb, serial, process, options.boot_timeout)
        if not boot_android.wait_for_boot_completed(adb, serial, process, options.boot_timeout):
            raise Failure("Android did not reach sys.boot_completed")
        boot_android.android_instance.booted(instance, identity)
    except BaseException:
        boot_android.disconnect_adb(adb, serial)
        boot_android.stop_guest(process)
        raise
    return Guest(adb, serial, process, log)


def stop(guest: Guest) -> None:
    boot_android.disconnect_adb(guest.adb, guest.serial)
    boot_android.stop_guest(guest.process)


def reboot(guest: Guest, boot_timeout: int) -> None:
    """`adb reboot`: the launcher restarts the guest in its own process. Waits for a new kernel and sys.boot_completed."""
    old = guest.boot_id()
    guest.adb_run("reboot", timeout=30)
    deadline = time.monotonic() + boot_timeout
    while time.monotonic() < deadline:
        guest.alive()
        time.sleep(3)
        try:
            if guest.adb_run("shell", "cat /proc/sys/kernel/random/boot_id", timeout=15).stdout.strip() not in ("", old) \
                    and guest.adb_run("shell", "getprop sys.boot_completed", timeout=15).stdout.strip() == "1":
                time.sleep(SETTLE_SECONDS)
                return
        except subprocess.TimeoutExpired:
            continue
    raise Failure("the guest did not boot again after `adb reboot`")


# ---- The checks.

def fresh_first_home(guest: Guest) -> str:
    """The fallback home never ran on a fresh data disk: the set-up wizard is the first home activity."""
    events = guest.events()
    activities = resumed(events)
    if any(component == FALLBACK_HOME for _, component in activities):
        raise Failure(f"the fallback home ran: {activities[:6]}")
    wizard = [t for t, component in activities if component.startswith(WIZARD_PACKAGE)]
    if not wizard:
        raise Failure(f"the set-up wizard never resumed on a fresh data disk: {activities[:6]}")
    return f"the wizard resumed at {wizard[0]:.1f} s, no fallback home"


def no_secondary_zygote(guest: Guest) -> str:
    """No 32-bit zygote and no 32-bit WebView relro process at a boot with no 32-bit package."""
    problems = []
    if guest.prop("sys.zygote_secondary.on_demand") != "1":
        problems.append("init does not hold the secondary zygote (sys.zygote_secondary.on_demand is not 1)")
    if guest.prop("init.svc.zygote_secondary") == "running":
        problems.append("init.svc.zygote_secondary is running")
    zygotes = guest.processes()
    if zygotes != ["zygote64"]:
        problems.append(f"the zygote processes are {zygotes}, not the 64-bit one alone")
    text = guest.log_text()
    errors = [line.strip() for line in text.splitlines() if RELRO_ERRORS.search(line)]
    if errors:
        problems.append(f"WebView relro errors: {errors[:3]}")
    if "WebViewLoader-armeabi" in text:
        problems.append("a 32-bit WebView relro process was started")
    illegal = [line.strip() for line in text.splitlines() if ILLEGAL.search(line)]
    if illegal:
        problems.append(f"illegal instruction lines: {illegal[:3]}")
    if problems:
        raise Failure("; ".join(problems))
    return "only zygote64 runs, init holds zygote_secondary, no relro error, no illegal instruction"


def probe_launches(guest: Guest, apk: pathlib.Path) -> str:
    """The first 32-bit package is installed and launches without a restart of Android."""
    server = guest.shell("pidof system_server").strip()
    notes = [getdents.install(guest, apk), getdents.run_probe(guest)]
    if guest.shell("pidof system_server").strip() != server:
        raise Failure("system_server restarted")
    if guest.processes() != ["zygote", "zygote64"]:
        raise Failure(f"the 32-bit zygote is not running after the launch: {guest.processes()}")
    notes.append("the 32-bit zygote runs, system_server kept its pid")
    return "; ".join(notes)


def boot_with_package(guest: Guest, boot_timeout: int) -> str:
    """A boot with a 32-bit package installed starts the 32-bit zygote, and the probe still launches."""
    boot_android.provision_guest(guest.adb, guest.serial)  # the wizard is disabled for the boots that follow
    time.sleep(PACKAGE_WRITE_SECONDS)
    guest.shell("sync")
    reboot(guest, boot_timeout)
    zygotes = guest.processes()
    if zygotes != ["zygote", "zygote64"]:
        raise Failure(f"the zygote processes are {zygotes} at a boot with a 32-bit package installed")
    activities = resumed(guest.events())
    if any(component == FALLBACK_HOME for _, component in activities):
        raise Failure(f"the fallback home ran at a boot with no credential: {activities[:6]}")
    if not launcher_resumed(guest.events()):
        raise Failure(f"the launcher did not resume: {activities[:6]}")
    return getdents.run_probe(guest) + "; the launcher is the first home activity"


def pin_boot(guest: Guest, boot_timeout: int) -> str:
    """With a PIN set the user stays locked, the fallback home runs, and the launcher waits for the credential."""
    out = guest.shell(f"locksettings set-pin {PIN}", timeout=60)
    if "set to" not in out.lower() and "pin" not in out.lower():
        raise Failure(f"locksettings set-pin said: {out.strip()[-200:]}")
    reboot(guest, boot_timeout)
    events = guest.events()
    activities = resumed(events)
    state = guest.shell("am get-started-user-state 0").strip()
    if "LOCKED" not in state or "UNLOCKED" in state:
        raise Failure(f"user 0 is {state!r} after a boot with a PIN set")
    if not any(component == FALLBACK_HOME for _, component in activities):
        raise Failure(f"the fallback home did not run for a user with a PIN: {activities[:6]}")
    if launcher_resumed(events):
        raise Failure(f"the launcher resumed before the credential was entered: {activities[:6]}")
    guest.shell(f"locksettings verify --old {PIN}", timeout=60)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        if launcher_resumed(guest.events()):
            return f"locked with a PIN: fallback home first, the launcher after the credential ({state})"
        time.sleep(2)
    raise Failure("the launcher did not resume after the credential was verified")


def pin_cleared(guest: Guest, boot_timeout: int) -> str:
    """After the PIN is cleared, the next boot has no fallback home again."""
    guest.shell(f"locksettings clear --old {PIN}", timeout=60)
    reboot(guest, boot_timeout)
    activities = resumed(guest.events())
    if any(component == FALLBACK_HOME for _, component in activities):
        raise Failure(f"the fallback home ran after the PIN was cleared: {activities[:6]}")
    if not launcher_resumed(guest.events()):
        raise Failure(f"the launcher did not resume: {activities[:6]}")
    return "no fallback home; the launcher is the first home activity"


def run(options: argparse.Namespace, adb: str, private: pathlib.Path, report: Report) -> None:
    clang = options.clang or shutil.which("clang++")
    lld = options.lld or shutil.which("ld.lld")
    if not clang or not lld:
        raise Failure("--clang and --lld (or clang++ and ld.lld on PATH) build the armeabi-v7a library")
    private.mkdir(parents=True, exist_ok=True)
    library = probe.compile_library(private / f"lib{probe.PROBE_LIBRARY}.so", clang=clang, lld=lld)
    apk = probe.build_apk(private / "getdents-probe.apk", library)
    guest = start_guest(options, adb, private / "guest")
    try:
        time.sleep(SETTLE_SECONDS)
        report.run("a fresh data disk lands in the set-up wizard, not the fallback home", lambda: fresh_first_home(guest))
        report.run("no 32-bit zygote and no 32-bit WebView relro at a boot with no 32-bit package",
                   lambda: no_secondary_zygote(guest))
        report.run("the first 32-bit application launches without a restart of Android", lambda: probe_launches(guest, apk))
        report.run("a boot with a 32-bit package installed starts the 32-bit zygote",
                   lambda: boot_with_package(guest, options.boot_timeout))
        report.run("a user with a PIN keeps the fallback home until the credential is entered",
                   lambda: pin_boot(guest, options.boot_timeout))
        report.run("a user whose PIN was cleared has no fallback home at the next boot",
                   lambda: pin_cleared(guest, options.boot_timeout))
        guest.alive()
    finally:
        stop(guest)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--emulator", type=pathlib.Path,
                        help="the macos-android17 uml-darwin-android17 (the launcher's default)")
    parser.add_argument("--release", type=pathlib.Path, help="installed Android release (default: accepted)")
    parser.add_argument("--engine", choices=("gadgets", "jit"), default="gadgets")
    parser.add_argument("--clang", help="clang++ that builds armv7 (default: on PATH)")
    parser.add_argument("--lld", help="ld.lld (default: on PATH)")
    parser.add_argument("--adb", default="adb", help="adb client to use")
    parser.add_argument("--adb-port", type=int,
                        default=slot_ports.slot_port(slot_ports.ADB_OFFSET, DEFAULT_ADB_PORT),
                        help="loopback port the launcher forwards adbd to (default: the guest slot's first port "
                        f"when GUEST_SLOT_PORT_BASE is set, else {DEFAULT_ADB_PORT})")
    parser.add_argument("--cpus", type=int, default=4)
    parser.add_argument("--memory", default="4G")
    parser.add_argument("--boot-timeout", type=int, default=900, help="seconds to wait for adbd and boot_completed")
    return parser


def main() -> int:
    options = build_parser().parse_args()
    if options.cpus <= 0 or options.boot_timeout <= 0:
        print("counts and timeouts must be positive", file=sys.stderr)
        return 2
    adb = boot_android.resolve_executable(options.adb, sdk_fallback=True)
    # Short, so every socket path below it stays within sun_path.
    private = pathlib.Path(tempfile.mkdtemp(prefix="uml-boothome-"))
    report = Report()
    try:
        run(options, str(adb), private, report)
        print("\n".join(f"{status:4} {name}: {detail}" for name, status, detail in report.rows))
        print("FAIL" if report.failed else "PASS")
        return 1 if report.failed else 0
    except (Failure, boot_android.LauncherError, subprocess.TimeoutExpired, OSError) as problem:
        print(f"FAIL: {problem}", file=sys.stderr)
        for log in sorted(private.glob("*/emulator.log")):
            print(f"{log.parent.name} launcher log tail:\n"
                  + "\n".join(log.read_text(errors="replace").splitlines()[-30:]), file=sys.stderr)
        return 1
    finally:
        shutil.rmtree(private, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
