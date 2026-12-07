#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Qualify the speech engine on an enforcing unsigned Android proof image."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Callable, TypeVar
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

import run_android_video_suspend as guest_tools

boot_android = guest_tools.boot_android
Failure = guest_tools.Failure
Guest = guest_tools.Guest
ENGINE = "android.kernarium.speech"
ESPEAK = "com.reecedunn.espeak"
SERVICE = f"{ENGINE}/.SpeechService"
TALKBACK = "com.google.android.accessibility.talkback"
TALKBACK_SERVICE = f"{TALKBACK}/com.google.android.marvin.talkback.TalkBackService"
PROBE = "org.example.andarium.speechprobe"
COUNTERS = frozenset({
    "requests", "nested", "completed", "failed", "cancelled", "chunks", "pending", "maxChunkBytes",
    "lastDeadlineMillis", "lastSubmissionMillis", "rebuilds", "engineIdentity", "innerError",
    "packageChange", "deadline", "clientReport", "byteLimit",
})
T = TypeVar("T")


def require(condition: bool, message: str) -> None:
    if not condition:
        raise Failure(message)


def until(description: str, seconds: float, poll: Callable[[], T | None]) -> T:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = poll()
        if result is not None:
            return result
        time.sleep(0.1)
    raise Failure(f"timed out waiting for {description}")


def adb_text(guest: Guest, *args: str, timeout: int = 15) -> str:
    result = guest.adb_run(*args, timeout=timeout)
    text = result.stdout.decode(errors="replace")
    require(result.returncode == 0, f"adb {args[0]} failed: {text[-400:]}")
    return text


def shell(guest: Guest, command: str, timeout: int = 15) -> str:
    return adb_text(guest, "shell", command, timeout=timeout)


def read_counters(text: str) -> dict[str, int]:
    counters: dict[str, int] = {}
    for line in text.splitlines():
        for field in line.split():
            key, sep, value = field.partition("=")
            if key not in COUNTERS or not sep:
                continue
            require(key not in counters and value.isascii() and value.isdecimal(),
                    f"malformed speech counter {key}")
            counters[key] = int(value)
    return counters if counters.keys() == COUNTERS else {}


def stats(guest: Guest) -> dict[str, int]:
    return read_counters(shell(guest, f"dumpsys -t 2 activity service {SERVICE}", timeout=4))


def read_replies(text: str) -> dict[int, dict[str, str]]:
    replies: dict[int, dict[str, str]] = {}
    current: dict[str, str] = {}
    for line in text.splitlines():
        key, sep, value = line.removeprefix("INSTRUMENTATION_STATUS: ").partition("=")
        if line.startswith("INSTRUMENTATION_STATUS: ") and sep:
            require(key not in current, f"duplicate instrumentation field {key}")
            current[key] = value
        elif line.startswith("INSTRUMENTATION_STATUS_CODE: "):
            if "verdict" in current:
                token = int(current.get("token", "0"))
                require(token not in replies, f"duplicate instrumentation token {token}")
                replies[token] = current
            current = {}
    return replies


class Probe:
    def __init__(self, guest: Guest, log: Path):
        self.guest = guest
        self.log = log
        self.token = 0
        with log.open("wb") as stream:
            self.process = subprocess.Popen([
                guest.adb, "-s", guest.serial, "shell", "am", "instrument", "-w", "-r",
                f"{PROBE}/.SpeechProbe",
            ], stdin=subprocess.DEVNULL, stdout=stream, stderr=stream)

    def await_reply(self, token: int, bound: int) -> dict[str, str]:
        def poll() -> dict[str, str] | None:
            output = self.log.read_text(errors="replace")
            reply = read_replies(output).get(token)
            if reply is not None:
                return reply
            require(self.process.poll() is None, f"speech probe ended: {output[-500:]}")
            return None
        return until("speech probe reply", bound, poll)

    def send(self, mode: str) -> int:
        self.token += 1
        shell(self.guest, f"am broadcast -a {PROBE}.COMMAND -p {PROBE} "
              f"--es mode {mode} --ei token {self.token}")
        return self.token

    def result(self, token: int, bound: int) -> dict[str, str]:
        reply = self.await_reply(token, bound)
        require(reply["verdict"] == "PASS", reply.get("diagnostic", "speech probe failed"))
        return reply

    def run(self, mode: str, bound: int = 35) -> dict[str, str]:
        return self.result(self.send(mode), bound)

    def close(self) -> None:
        if self.process.poll() is None:
            try:
                self.send("close")
                self.process.wait(timeout=12)
            except (Failure, OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait(timeout=5)


def center(bounds: str) -> tuple[int, int]:
    match = re.fullmatch(r"\[(\d+),(\d+)\]\[(\d+),(\d+)\]", bounds)
    require(match is not None, "speech settings returned malformed bounds")
    x1, y1, x2, y2 = map(int, match.groups())
    require(x2 > x1 and y2 > y1, "speech settings target has empty bounds")
    return (x1 + x2) // 2, (y1 + y2) // 2


def node_center(hierarchy: str, attribute: str, expected: str) -> tuple[int, int] | None:
    root = ET.fromstring(hierarchy)
    for node in root.iter("node"):
        if node.get(attribute) == expected and node.get("enabled") == "true":
            return center(node.get("bounds", ""))
    return None


def select_engine(guest: Guest) -> None:
    def tap(attribute: str, value: str) -> None:
        def read() -> tuple[int, int] | None:
            path = "/data/local/tmp/kernarium-speech-settings.xml"
            report = shell(guest, f"uiautomator dump {path} && cat {path}", timeout=10)
            _, _, xml = report.partition("<?xml")
            if not xml:
                return None
            return node_center("<?xml" + xml, attribute, value)

        x, y = until(f"speech settings item {value}", 20, read)
        shell(guest, f"input tap {x} {y}")

    shell(guest, "am start -W -a com.android.settings.TTS_SETTINGS")
    tap("text", "Preferred engine")
    tap("text", "iOS voices")
    # A built-in privileged system engine is trusted by Settings and needs no dialog.
    until("speech engine selected", 10, lambda: True if
          shell(guest, "settings get secure tts_default_synth").strip() == ENGINE else None)
    shell(guest, "input keyevent KEYCODE_HOME")


def process_context(guest: Guest, package: str) -> str:
    for line in shell(guest, "ps -A -o LABEL,NAME").splitlines():
        fields = line.split()
        if len(fields) != 2 or fields[1] != package:
            continue
        if re.fullmatch(r"u:r:[a-zA-Z][a-zA-Z0-9_]*:s0(?::[a-z0-9,]+)?", fields[0]):
            return fields[0]
    raise Failure(f"no SELinux process label for {package}")


def assert_identity(counters: dict[str, int]) -> None:
    require(bool(counters) and counters["nested"] == 0 and counters["engineIdentity"] in (0, 1),
            "nested request, unexpected bound engine, or missing counters")


def restore_espeak(guest: Guest) -> None:
    result = shell(guest, f"cmd package install-existing --user 0 {ESPEAK}")
    require("installed for user: 0" in result or ESPEAK in result, "could not restore eSpeak NG")
    require("enabled" in shell(guest, f"pm enable {ESPEAK}"), "could not enable eSpeak NG")


def guest_millis(uptime: str) -> int:
    value, *_ = uptime.split()
    seconds, dot, fraction = value.partition(".")
    require(dot == "." and seconds.isdecimal() and fraction.isdecimal(), "unexpected guest uptime")
    return int(seconds) * 1000 + int((fraction + "000")[:3])


def loss_path(before: dict[str, int], after: dict[str, int], submitted: dict[str, int],
              error_at: int, command_at: int, disable: bool) -> str:
    assert_identity(after)
    keys = ("innerError", "packageChange", "deadline", "clientReport")
    changes = {name: after[name] - before[name] for name in keys}
    endings = [name for name, delta in changes.items() if delta]
    require(len(endings) == 1 and changes[endings[0]] == 1,
            f"expected one ending path, observed {changes}")
    path = endings[0]
    expected = submitted["lastSubmissionMillis"] + submitted["lastDeadlineMillis"]
    require(submitted["lastSubmissionMillis"] <= error_at, "error predates chunk submission")
    if disable:
        require(path in ("innerError", "packageChange") and abs(error_at - command_at) <= 2000,
                "disable did not report an immediate service error")
    elif path == "clientReport":
        require(error_at <= expected + 500, "client error callback missed the deadline")
    else:
        require(path == "deadline" and abs(error_at - expected) <= 500,
                "process loss did not report a service error at the chunk deadline")
    return path


def espeak_loss(guest: Guest, probe: Probe, disable: bool) -> str:
    before = stats(guest)
    assert_identity(before)
    token = probe.send("losing")

    def pending() -> dict[str, int] | None:
        now = stats(guest)
        return now if now and now["pending"] == 1 and now["chunks"] == before["chunks"] + 1 else None

    submitted = until("queued inner file synthesis", 10, pending)
    command = f"pm disable-user --user 0 {ESPEAK}" if disable else f"am force-stop --user 0 {ESPEAK}"
    command_result = shell(guest, command)
    command_at = guest_millis(shell(guest, "cat /proc/uptime"))
    if disable:
        require("disabled-user" in command_result, "guest shell refused to disable eSpeak NG")
    after = probe.result(token, 32)
    counters = stats(guest)
    path = loss_path(before, counters, submitted, int(after["error_at_ms"]), command_at, disable)
    if disable:
        probe.run("unusable", 12)
        require("enabled" in shell(guest, f"pm enable {ESPEAK}"), "guest shell refused to enable eSpeak NG")
    probe.run("cold")
    recovered = stats(guest)
    assert_identity(recovered)
    require(recovered["rebuilds"] == counters["rebuilds"] + 1 and recovered["engineIdentity"] == 1,
            "eSpeak NG did not recover after exactly one rebuild")
    return path


def talkback(guest: Guest, enabled: bool) -> None:
    service = TALKBACK_SERVICE if enabled else '""'
    shell(guest, f"settings put secure enabled_accessibility_services {service}; "
          f"settings put secure accessibility_enabled {int(enabled)}")


def talkback_switches(guest: Guest) -> Counter[str]:
    output = shell(guest, "logcat -d -s FailoverTextToSpeech:I")
    return Counter(line for line in output.splitlines() if "Switched to TTS engine" in line)


def speech_from_talkback(guest: Guest, locked: bool,
                         previous_switches: Counter[str]) -> Counter[str]:
    before = stats(guest).get("completed", 0)

    def bound() -> bool | None:
        output = shell(guest, "dumpsys -t 3 accessibility", timeout=5)
        return True if any(TALKBACK in line and re.search(r"Service\[|Bound services", line, re.I)
                           for line in output.splitlines()) else None

    until("bound TalkBack service", 18, bound)
    # TalkBack speaks a screen transition. In Direct Boot the wake is the lock screen.
    if locked:
        shell(guest, "input keyevent KEYCODE_SLEEP")
        shell(guest, "input keyevent KEYCODE_WAKEUP")
    else:
        shell(guest, "am start -W -a android.settings.SETTINGS")
    until("TalkBack speech via iOS voices", 15, lambda: True if
          stats(guest).get("completed", 0) > before else None)
    switches = talkback_switches(guest)
    require(all(ENGINE in line for line in switches - previous_switches),
            "TalkBack switched away from the selected engine")
    return switches


def policy_denials(log: str, espeak_context: str) -> list[str]:
    types = {"kernarium_speech", espeak_context.split(":")[2]}
    return [
        line for line in log.splitlines() if "avc: denied" in line
        and types.intersection(re.findall(r"[st]context=u:r:([A-Za-z0-9_]+):", line))
    ]


def check_logs(guest: Guest, espeak_context: str) -> None:
    guest_tools.check_color_crashes(guest, primary_failed=False)
    log = shell(guest, "logcat -b all -d", timeout=30)
    denials = policy_denials(log, espeak_context)
    require(not denials, f"SELinux denied speech operation: {denials[0] if denials else ''}")


def rows(guest: Guest, probe: Probe) -> None:
    require(shell(guest, "getenforce").strip() == "Enforcing", "the proof image must enforce SELinux")
    probe.run("fresh")
    select_engine(guest)
    probe.run("hold")
    probe.run("selected")
    probe.run("cold")
    require(process_context(guest, ENGINE).split(":")[2] == "kernarium_speech", "speech engine is in the wrong SELinux domain")
    espeak_context = process_context(guest, ESPEAK)
    assert_identity(stats(guest))
    print("PASS 1 fresh default and selected engine label", flush=True)

    before = stats(guest)
    times = probe.run("latency", 110)
    require(stats(guest)["completed"] >= before["completed"] + 7, "engine did not serve the latency samples")
    print(f"PASS 2 latency direct={times['direct_ms']} ms delegated={times['delegated_ms']} ms", flush=True)

    pcm = probe.run("memfd")
    before = stats(guest)
    probe.run("slow", 320)
    slow = stats(guest)
    require(slow["chunks"] - before["chunks"] >= 134 and 0 < slow["maxChunkBytes"] < 4 * 1024 * 1024
            and slow["byteLimit"] == before["byteLimit"], "long, slow synthesis did not respect chunk bounds")
    print(f"PASS 3 memfd PCM equality ({pcm['bytes']} bytes) and bounded slow chunks", flush=True)

    try:
        require("Success" in shell(guest, f"pm uninstall --user 0 {ESPEAK}"),
                "guest did not remove eSpeak NG for user 0")
        probe.run("unusable")
        assert_identity(stats(guest))
        restore_espeak(guest)
        probe.run("cold")
        require("disabled-user" in shell(guest, f"pm disable-user --user 0 {ESPEAK}"),
                "guest shell refused to disable eSpeak NG")
        probe.run("unusable")
        assert_identity(stats(guest))
    finally:
        restore_espeak(guest)
    probe.run("release")
    shell(guest, f"am force-stop --user 0 {ENGINE}")
    shell(guest, f"am force-stop --user 0 {ESPEAK}")
    require(not any(line.split()[-1:] == [ESPEAK]
                    for line in shell(guest, "ps -A -o NAME").splitlines()), "eSpeak NG was warm")
    probe.run("hold")
    probe.run("cold")
    probe.run("busy", 45)
    assert_identity(stats(guest))
    print("PASS 4 no self-binding with eSpeak NG absent, disabled, cold and busy", flush=True)

    try:
        path = espeak_loss(guest, probe, disable=True)
        print(f"PASS 4a package disabled mid-chunk, ended via {path}", flush=True)
    finally:
        restore_espeak(guest)
    path = espeak_loss(guest, probe, disable=False)
    print(f"PASS 4b process loss, ended via {path}", flush=True)

    probe.run("flush", 55)
    print("PASS 6 caller-specific queue flush", flush=True)
    check_logs(guest, espeak_context)
    switches = talkback_switches(guest)
    for _ in range(20):
        shell(guest, "input keyevent KEYCODE_HOME")
        talkback(guest, True)
        switches = speech_from_talkback(guest, locked=False, previous_switches=switches)
        talkback(guest, False)
        shell(guest, f"am force-stop --user 0 {TALKBACK}")
    print("PASS 7 twenty TalkBack init and speak cycles", flush=True)

    voices = probe.run("voices")
    print(f"PASS 8 eSpeak NG voice locales ({voices['voices']})", flush=True)
    check_logs(guest, espeak_context)


@contextmanager
def boot(options: argparse.Namespace, adb: Path, private: Path, attempt: str, locked: bool = False):
    launch = boot_android.parse_arguments([
        "--release", str(options.release), "--emulator", str(options.emulator),
        "--instance", str(private / "instance"), "--adb-port", str(options.adb_port),
        "--cpus", "8", "--memory", options.memory, "--display", "offscreen", "--audio-output", "null",
        "--engine", "gadgets",
    ])
    emulator = boot_android.resolve_executable(launch.emulator)
    release = boot_android.release_path(launch.release)
    data = private / "instance"
    data.mkdir(exist_ok=True)
    command = boot_android.emulator_command(launch, release, data / boot_android.android_instance.DATA_DISK, emulator)
    log = private / f"{attempt}.log"
    with log.open("wb") as stream:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=stream, stderr=stream,
                                   env={**os.environ, "TMPDIR": str(private)}, start_new_session=True)
    serial = f"127.0.0.1:{launch.adb_port}"
    try:
        boot_android.wait_for_adb(adb, serial, process, options.boot_timeout)
        if not boot_android.wait_for_boot_completed(adb, serial, process, options.boot_timeout):
            raise Failure("guest did not complete boot")
        if not locked:
            boot_android.provision_guest(adb, serial)
        guest = Guest(str(adb), serial, process, log, private / "unused-video.log",
                      guest_tools.Console(private / f"uml-kern{process.pid}", private))
        yield guest
    finally:
        boot_android.disconnect_adb(adb, serial)
        boot_android.stop_guest(process)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release", type=Path, required=True)
    parser.add_argument("--probe-apk", type=Path, required=True)
    parser.add_argument("--emulator", type=Path, required=True)
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--adb-port", type=int, default=guest_tools.slot_ports.slot_port(0, 5598))
    parser.add_argument("--boot-timeout", type=int, default=600)
    parser.add_argument("--memory", default="4G")
    parser.add_argument("--work-dir", type=Path)
    options = parser.parse_args()
    if not options.probe_apk.is_file():
        parser.error("missing speech probe APK")
    if options.boot_timeout < 1:
        parser.error("--boot-timeout must be positive")
    try:
        adb = boot_android.resolve_executable(options.adb, sdk_fallback=True)
        with tempfile.TemporaryDirectory(prefix="android-speech-", dir=options.work_dir) as directory:
            private = Path(directory)
            with boot(options, adb, private, "first") as guest:
                shell(guest, "input keyevent KEYCODE_WAKEUP")
                shell(guest, "wm dismiss-keyguard")
                require("Success" in adb_text(guest, "install", str(options.probe_apk), timeout=90),
                        "APK installation failed")
                probe = Probe(guest, private / "instrumentation.log")
                try:
                    require(probe.await_reply(0, 18)["verdict"] == "READY", "probe did not become ready")
                    rows(guest, probe)
                finally:
                    probe.close()
                    guest_tools.check_color_crashes(guest, primary_failed=sys.exc_info()[0] is not None)
                talkback(guest, True)
                # This credential exists only on the disposable test disk. The second boot never enters it.
                require("set" in shell(guest, "locksettings set-pin 4368"), "could not arm Direct Boot test")
                shell(guest, "sync")
            with boot(options, adb, private, "locked", locked=True) as guest:
                try:
                    require(shell(guest, "cmd user is-user-unlocked 0").strip() == "false",
                            "user was already unlocked at start of TalkBack Direct Boot row")
                    speech_from_talkback(guest, locked=True, previous_switches=Counter())
                    require(shell(guest, "cmd user is-user-unlocked 0").strip() == "false",
                            "user unlocked during the TalkBack Direct Boot row")
                    require(process_context(guest, ENGINE).split(":")[2] == "kernarium_speech", "wrong Direct Boot domain")
                    print("PASS 5 TalkBack spoke before first unlock", flush=True)
                    check_logs(guest, process_context(guest, ESPEAK))
                    print("PASS 9 no SELinux denials in either speech boot", flush=True)
                finally:
                    guest_tools.check_color_crashes(guest, primary_failed=sys.exc_info()[0] is not None)
    except (Failure, boot_android.LauncherError, subprocess.SubprocessError, OSError, ValueError, ET.ParseError) as exc:
        print(f"FAIL Android speech proof: {exc}", file=sys.stderr)
        return 1
    print("PASS Android speech proof")
    return 0


if __name__ == "__main__":
    sys.exit(main())
