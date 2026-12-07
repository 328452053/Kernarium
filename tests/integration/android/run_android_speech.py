#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Qualify the speech engine on an enforcing unsigned Android proof image."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import dataclass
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
import run_android_root_safe_mode as root_tools

boot_android = guest_tools.boot_android
Failure = guest_tools.Failure
Guest = guest_tools.Guest
ENGINE = "android.kernarium.speech"
ESPEAK = "com.reecedunn.espeak"
SERVICE = f"{ENGINE}/.SpeechService"
TALKBACK = "com.android.talkback"
TALKBACK_SERVICE = f"{TALKBACK}/com.google.android.marvin.talkback.TalkBackService"
PROBE = "org.example.andarium.speechprobe"
COUNTERS = frozenset({
    "requests", "nested", "completed", "failed", "cancelled", "chunks", "pending", "maxChunkBytes",
    "lastDeadlineMillis", "lastSubmissionMillis", "rebuilds", "engineIdentity", "ready", "innerError",
    "packageChange", "deadline", "clientReport", "byteLimit", "lastDeadlineAtMillis", "nowMillis", "pausedMillis",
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


class GuestLog:
    def __init__(self, guest: Guest, path: Path):
        self.guest = guest
        self.path = path
        self.sequence = 0

    @contextmanager
    def capture(self, *, drain: bool):
        with self.path.open("wb") as stream:
            self.process = subprocess.Popen([self.guest.adb, "-s", self.guest.serial,
                "logcat", "-b", "all", "-v", "threadtime"], stdin=subprocess.DEVNULL, stdout=stream, stderr=stream)
        try:
            yield self
        finally:
            primary_failed = sys.exc_info()[0] is not None
            if not drain and self.process.poll() is None:
                self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
                if drain and not primary_failed:
                    raise Failure("continuous guest log collection did not reach EOF after shutdown")

    def require_live(self) -> None:
        require(self.process.poll() is None, "continuous guest log collection ended")

    def mark(self, name: str) -> int:
        self.sequence += 1
        message = f"{name}-{self.sequence}"
        offset = self.path.stat().st_size
        shell(self.guest, f"log -t TtsProof {message}")

        def position() -> int | None:
            self.require_live()
            with self.path.open("rb") as stream:
                stream.seek(offset)
                for line in iter(stream.readline, b""):
                    if re.search(rb"\bTtsProof\s*:\s*" + message.encode() + rb"\n$", line):
                        return stream.tell()
            return None

        return until(f"guest log marker {name}", 8, position)

    def since(self, start: int, end: int | None = None) -> str:
        self.require_live()
        with self.path.open("rb") as stream:
            stream.seek(start)
            return stream.read(-1 if end is None else end - start).decode(errors="replace")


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


def wait_for_rebuild(guest: Guest, rebuilds: int) -> None:
    def rebuilt() -> bool | None:
        current = stats(guest)
        return True if (current and current["rebuilds"] > rebuilds and current["ready"] == 1
                        and current["engineIdentity"] == 1) else None

    until("ready eSpeak NG client after package broadcast", 10, rebuilt)


def guest_millis(uptime: str) -> int:
    value, *_ = uptime.split()
    seconds, dot, fraction = value.partition(".")
    require(dot == "." and seconds.isdecimal() and fraction.isdecimal(), "unexpected guest uptime")
    return int(seconds) * 1000 + int((fraction + "000")[:3])


class ClockDiscontinuity(Failure):
    pass


@dataclass(frozen=True)
class ClockMap:
    low: int
    high: int
    paused: int

    def verify(self, later: ClockMap) -> None:
        if self.paused != later.paused or max(self.low, later.low) > min(self.high, later.high):
            raise ClockDiscontinuity("guest clock changed across the speech row")


def clock_map(guest: Guest) -> ClockMap:
    report = shell(guest, f'echo "before_time=$(cat /proc/uptime)"; '
                   f'dumpsys -t 2 activity service {SERVICE}; echo "after_time=$(cat /proc/uptime)"', timeout=6)
    bracket = dict(line.split("=", 1) for line in report.splitlines()
                   if line.startswith(("before_time=", "after_time=")))
    counters = read_counters(report)
    require(len(bracket) == 2 and bool(counters), "could not bracket the engine clock")
    clock = counters["nowMillis"]
    # /proc/uptime reports only centiseconds. Include its full quantization interval.
    return ClockMap(clock - guest_millis(bracket["after_time"]) - 9,
                    clock - guest_millis(bracket["before_time"]), counters["pausedMillis"])


def timed_row(guest: Guest, name: str, operation: Callable[[ClockMap], T]) -> T:
    try:
        return operation(clock_map(guest))
    except ClockDiscontinuity as problem:
        print(f"RETRY {name} {problem}", flush=True)
        return operation(clock_map(guest))


def expected_loss_duration(units: int) -> int:
    return max(2000, (3000 * units + 13) // 14)  # The loss fixtures are plain 1x chunks.


def loss_path(before: dict[str, int], after: dict[str, int], submitted: dict[str, int],
              error_at: int, command_start: int, command_end: int, units: int, disable: bool) -> str:
    assert_identity(after)
    keys = ("innerError", "packageChange", "deadline", "clientReport")
    changes = {name: after[name] - before[name] for name in keys}
    endings = [name for name, delta in changes.items() if delta]
    require(len(endings) == 1 and changes[endings[0]] == 1,
            f"expected one ending path, observed {changes}")
    path = endings[0]
    duration = expected_loss_duration(units)
    expected = submitted["lastSubmissionMillis"] + duration
    require(submitted["lastDeadlineMillis"] == duration and after["lastDeadlineAtMillis"] == expected,
            "unexpected duration for the loss fixture")
    require(submitted["lastSubmissionMillis"] <= command_start <= command_end,
            "guest command did not follow chunk submission")
    require(command_start <= error_at, "error predates the loss command")
    if disable:
        require(path in ("innerError", "packageChange") and error_at <= command_end + 2000,
                "disable did not report an immediate service error")
    elif path == "clientReport":
        require(error_at < expected, "late client error callback beat the deadline")
    else:
        require(path == "deadline" and expected <= error_at <= expected + 500,
                "process loss did not report a service error at the chunk deadline")
    return path


def pid_values(pids: str) -> set[int]:
    require(all(pid.isdecimal() for pid in pids.split()), "invalid guest process IDs")
    return {int(pid) for pid in pids.split()}


def loss_bracket(output: str) -> tuple[int, int]:
    bracket = dict(line.split("=", 1) for line in output.splitlines()
                   if line.startswith(("before_pid=", "after_pid=", "before_time=", "after_time=")))
    require(len(bracket) == 4, "loss command did not produce a complete guest bracket")
    prior, later = pid_values(bracket["before_pid"]), pid_values(bracket["after_pid"])
    require(bool(prior) and not prior.intersection(later), "the loss command did not remove the original process")
    return guest_millis(bracket["before_time"]), guest_millis(bracket["after_time"])


def check_lost_window(guest: Guest, probe: Probe, deadline: int) -> None:
    until("end of the lost ID's deadline window", 35, lambda: True if
          stats(guest).get("nowMillis", 0) >= deadline + 500 else None)
    probe.run("check-lost")


def espeak_loss(guest: Guest, probe: Probe, disable: bool, mapping: ClockMap) -> tuple[str, str]:
    before = stats(guest)
    assert_identity(before)
    token = probe.send("losing")

    def pending() -> dict[str, int] | None:
        now = stats(guest)
        return now if now and now["pending"] == 1 and now["chunks"] == before["chunks"] + 1 else None

    submitted = until("queued inner file synthesis", 10, pending)
    command = f"pm disable-user --user 0 {ESPEAK}" if disable else f"am force-stop --user 0 {ESPEAK}"
    command_result = shell(guest,
        f'echo "before_pid=$(pidof {ESPEAK})"; echo "before_time=$(cat /proc/uptime)"; '
        f'{command} && {{ echo "after_time=$(cat /proc/uptime)"; echo "after_pid=$(pidof {ESPEAK})"; }}')
    shell_start, shell_end = loss_bracket(command_result)
    command_start, command_end = shell_start + mapping.low, shell_end + mapping.high
    if disable:
        require("disabled-user" in command_result, "guest shell refused to disable eSpeak NG")
    after = probe.result(token, 32)
    counters = stats(guest)
    if disable:
        probe.run("unusable", 12)
        require("enabled" in shell(guest, f"pm enable {ESPEAK}"), "guest shell refused to enable eSpeak NG")
        wait_for_rebuild(guest, counters["rebuilds"])
    pcm = probe.run("cold")["pcm"]
    recovered = stats(guest)
    assert_identity(recovered)
    require(recovered["rebuilds"] == counters["rebuilds"] + 1 and recovered["engineIdentity"] == 1,
            "eSpeak NG did not recover after exactly one rebuild")
    deadline = counters["lastDeadlineAtMillis"]
    check_lost_window(guest, probe, deadline)
    mapping.verify(clock_map(guest))
    path = loss_path(before, counters, submitted, int(after["error_at_ms"]), command_start, command_end,
                     int(after["utf16_units"]), disable)
    print(f"loss command bracket {command_start}..{command_end} ms error={after['error_at_ms']} ms "
          f"deadline={deadline} ms", flush=True)
    return path, pcm


def pipeline_outcome(before: dict[str, int], after: dict[str, int], units: int,
                     start: int, error: int, first_audio: int) -> None:
    duration = expected_loss_duration(units)
    deadline = after["lastSubmissionMillis"] + duration
    require(after["chunks"] == before["chunks"] + 2 and after["deadline"] == before["deadline"] + 1
            and after["lastDeadlineMillis"] == duration and after["lastDeadlineAtMillis"] == deadline,
            "the pipelined second chunk did not reach its independently computed deadline")
    require(deadline <= error <= deadline + 1000, "pipelined error outside its deadline window")
    require(error <= start + first_audio - 5000, "VOID 4c: the older audio did not have five seconds left")


def pipeline_loss(guest: Guest, probe: Probe, mapping: ClockMap) -> str:
    before = stats(guest)
    setup = probe.run("pipeline-start", 30)

    def first_pending() -> bool | None:
        now = stats(guest)
        return True if now and now["chunks"] == before["chunks"] + 1 and now["pending"] == 1 else None

    until("first wrapper chunk pending behind the short direct utterance", 10, first_pending)
    result = probe.run("pipeline-end", 35)
    after = stats(guest)
    assert_identity(after)
    pcm = probe.run("cold")["pcm"]
    recovered = stats(guest)
    require(recovered["rebuilds"] == before["rebuilds"] + 1 and recovered["engineIdentity"] == 1,
            "wrapper did not recover once after the pipeline deadline")
    check_lost_window(guest, probe, after["lastDeadlineAtMillis"])
    mapping.verify(clock_map(guest))
    pipeline_outcome(before, after, int(setup["utf16_units"]), int(result["started_ms"]),
                     int(result["error_at_ms"]), int(setup["first_chunk_ms"]))
    return pcm


def talkback(guest: Guest, enabled: bool) -> None:
    service = TALKBACK_SERVICE if enabled else '""'
    shell(guest, f"settings put secure enabled_accessibility_services {service}; "
          f"settings put secure accessibility_enabled {int(enabled)}")


def user_locked(guest: Guest) -> bool:
    return shell(guest, "am get-started-user-state 0").strip() == "RUNNING_LOCKED"


def talkback_spoke(output: str, uid: int, pids: set[int]) -> bool:
    for match in re.finditer(r"\btts_speak_success\s*:\s*\[([^,]+),\s*(\d+),\s*(\d+),\s*(\d+),", output):
        engine, caller, pid, units = match.groups()
        if engine == ENGINE and int(caller) == uid and int(pid) in pids and int(units) > 0:
            return True
    return False


def talkback_failed_over(output: str, pids: set[int]) -> bool:
    # TextToSpeech logs the engine at the binding client, even with TalkBack's info logs disabled.
    switches = re.finditer(r"^\S+ \S+\s+(\d+)\s+\d+\s+I TextToSpeech\s*:"
                           r"\s*Sucessfully bound to (\S+)", output, re.M)
    return any(int(switch[1]) in pids and switch[2] != ENGINE for switch in switches)


def speech_from_talkback(guest: Guest, log: GuestLog, locked: bool) -> set[int]:

    def bound() -> bool | None:
        # The accessibility dump names bound services by their localized label.
        output = shell(guest, f"dumpsys -t 3 activity -a services {TALKBACK_SERVICE}", timeout=5)
        return True if re.search(r"\brequested=true received=true hasBound=true\b", output) else None

    until("bound TalkBack service", 18, bound)
    packages = shell(guest, f"pm list packages --user 0 -U {TALKBACK}")
    match = re.search(rf"^package:{re.escape(TALKBACK)} uid:(\d+)$", packages, re.M)
    require(match is not None, "could not identify the TalkBack UID")
    pids = pid_values(shell(guest, f"pidof {TALKBACK}"))
    require(bool(pids), "could not identify the TalkBack process")
    mark = log.mark("talkback")
    # TalkBack speaks a screen transition. In Direct Boot the wake is the lock screen.
    if locked:
        shell(guest, "input keyevent KEYCODE_SLEEP")
        shell(guest, "input keyevent KEYCODE_WAKEUP")
    else:
        shell(guest, "am start -W -a android.settings.SETTINGS")
    until("TalkBack playback through the selected engine", 15, lambda: True if
          talkback_spoke(log.since(mark), int(match[1]), pids) else None)
    return pids


def check_talkback_switches(log: GuestLog, start: int, end: int, pids: set[int]) -> None:
    require(not talkback_failed_over(log.since(start, end), pids),
            "TalkBack switched away from the selected engine")


def talkback_cycle(guest: Guest, log: GuestLog) -> None:
    shell(guest, "input keyevent KEYCODE_HOME")
    start = log.mark("talkback-enable")
    talkback(guest, True)
    pids = speech_from_talkback(guest, log, locked=False)
    talkback(guest, False)
    shell(guest, f"am force-stop --user 0 {TALKBACK}")
    check_talkback_switches(log, start, log.mark("talkback-disabled"), pids)


def policy_denials(log: str, espeak_context: str) -> list[str]:
    return [
        line for line in log.splitlines() if re.search(r"\bavc:\s+denied\b", line)
        and re.search(r"\bpermissive=0\b", line)
        and any(context.startswith(("u:r:kernarium_speech:", "u:object_r:kernarium_speech:"))
                or context == espeak_context for context in re.findall(r"\b[st]context=(\S+)", line))
    ]


def check_logs(log: GuestLog, espeak_context: str) -> None:
    require(log.process.poll() is not None, "continuous guest log collection is still running")
    denials = policy_denials(log.path.read_text(errors="replace"), espeak_context)
    require(not denials, f"SELinux denied speech operation: {denials[0] if denials else ''}")


def rows(guest: Guest, probe: Probe, log: GuestLog) -> str:
    require(shell(guest, "getenforce").strip() == "Enforcing", "the proof image must enforce SELinux")
    probe.run("fresh")
    select_engine(guest)
    probe.run("hold")
    probe.run("selected")
    pcm = probe.run("cold")["pcm"]
    control = probe.run("cold-controls")["pcm"]
    require(process_context(guest, ENGINE).split(":")[2] == "kernarium_speech", "speech engine is in the wrong SELinux domain")
    espeak_context = process_context(guest, ESPEAK)
    assert_identity(stats(guest))
    print(f"PASS 1 fresh default and selected engine label; direct/delegated {pcm}; direct/direct {control}",
          flush=True)

    before = stats(guest)
    times = probe.run("latency", 110)
    require(stats(guest)["completed"] >= before["completed"] + 7, "engine did not serve the latency samples")
    print(f"PASS 2 latency direct={times['direct_ms']} ms delegated={times['delegated_ms']} ms; "
          f"direct/delegated {times['pcm']}", flush=True)

    pcm = probe.run("memfd")
    before = stats(guest)
    probe.run("slow", 320)
    slow = stats(guest)
    require(slow["chunks"] - before["chunks"] >= 134 and 0 < slow["maxChunkBytes"] < 4 * 1024 * 1024
            and slow["byteLimit"] == before["byteLimit"], "long, slow synthesis did not respect chunk bounds")
    print(f"PASS 3 memfd matches callbacks and bounded slow chunks; direct/delegated {pcm['pcm']}", flush=True)

    before = stats(guest)
    markup = probe.run("markup", 60)
    after = stats(guest)
    require(after["chunks"] == before["chunks"] + 1, "markup was not submitted as one chunk")
    probe.run("markup-limit", 32)
    limited = stats(guest)
    require(limited["chunks"] == after["chunks"] + 1 and limited["byteLimit"] == after["byteLimit"] + 1,
            "long markup did not fail at the byte limit")
    print(f"PASS 3b whole markup and limit error; direct/delegated {markup['pcm']}", flush=True)

    try:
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
    pcm = probe.run("cold")["pcm"]
    probe.run("busy", 45)
    assert_identity(stats(guest))
    print(f"PASS 4 no self-binding with eSpeak NG absent, disabled, cold and busy; direct/delegated {pcm}",
          flush=True)

    try:
        path, pcm = timed_row(guest, "4a", lambda mapping: espeak_loss(guest, probe, True, mapping))
        print(f"PASS 4a package disabled mid-chunk, ended via {path}; recovery direct/delegated {pcm}", flush=True)
    finally:
        restore_espeak(guest)
    path, pcm = timed_row(guest, "4b", lambda mapping: espeak_loss(guest, probe, False, mapping))
    print(f"PASS 4b process loss, ended via {path}; recovery direct/delegated {pcm}", flush=True)
    pcm = timed_row(guest, "4c", lambda mapping: pipeline_loss(guest, probe, mapping))
    print(f"PASS 4c pipelined deadline stopped older PCM and rebuilt once; recovery direct/delegated {pcm}",
          flush=True)

    probe.run("flush", 55)
    print("PASS 6 caller-specific queue flush", flush=True)
    for _ in range(20):
        talkback_cycle(guest, log)
    print("PASS 7 twenty TalkBack init and speak cycles", flush=True)

    voices = probe.run("voices")
    print(f"PASS 8 eSpeak NG voice locales ({voices['voices']}) and selections ({voices['selections']})", flush=True)
    return espeak_context


@contextmanager
def boot(options: argparse.Namespace, adb: Path, private: Path, attempt: str, *,
         locked: bool = False, root: bool = False):
    launch = boot_android.parse_arguments([
        "--release", str(options.release), "--emulator", str(options.emulator),
        "--instance", str(private / "instance"), "--adb-port", str(options.adb_port),
        "--cpus", "8", "--memory", options.memory, "--display", "offscreen", "--audio-output", "null",
        "--engine", "gadgets",
        *(["--root"] if root else []),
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
        guest = Guest(str(adb), serial, process, log, private / "unused-video.log",
                      guest_tools.Console(private / f"uml-kern{process.pid}", private))
        with GuestLog(guest, private / f"{attempt}-logcat.log").capture(drain=not root) as guest_log:
            try:
                if not boot_android.wait_for_boot_completed(adb, serial, process, options.boot_timeout):
                    raise Failure("guest did not complete boot")
                if not locked and not root:
                    boot_android.provision_guest(adb, serial)
                yield guest, guest_log
                if not root:
                    guest_log.require_live()
            finally:
                # Keep ADB and logcat attached while the emulator shuts down.
                boot_android.stop_guest(process)
        guest_tools.check_color_crashes(guest, primary_failed=False)
    finally:
        boot_android.disconnect_adb(adb, serial)
        if process.poll() is None:
            boot_android.stop_guest(process)


def install_probe(guest: Guest, apk: Path) -> None:
    shell(guest, "input keyevent KEYCODE_WAKEUP")
    shell(guest, "wm dismiss-keyguard")
    require("Success" in adb_text(guest, "install", str(apk), timeout=90), "APK installation failed")


def check_absent_package(options: argparse.Namespace, adb: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="speech-root-", dir=options.work_dir) as directory:
        private = Path(directory)
        with boot(options, adb, private, "absent", root=True) as (guest, _):
            try:
                require(shell(guest, "getenforce").strip() == "Enforcing", "rooted proof boot must enforce SELinux")
                rooted = root_tools.Launch(str(adb), guest.serial, guest.process, guest.log)
                root_tools.set_up_magisk_app(rooted, options)
                require("uid=0" in root_tools.grant_shell_su(rooted), "test shell did not gain root")
                require(shell(guest, "getenforce").strip() == "Enforcing", "test root must preserve SELinux enforcing")
                install_probe(guest, options.probe_apk)
                select_engine(guest)
                probe = Probe(guest, private / "instrumentation.log")
                try:
                    require(probe.await_reply(0, 18)["verdict"] == "READY", "probe did not become ready")
                    probe.run("hold")
                    require(rooted.su(f"pm uninstall --user 0 {ESPEAK}") == "Success",
                            "test root did not remove eSpeak NG for user 0")
                    packages = shell(guest, f"pm list packages --user 0 {ESPEAK}").splitlines()
                    require(f"package:{ESPEAK}" not in packages, "eSpeak NG is still installed for user 0")
                    probe.run("unusable")
                    assert_identity(stats(guest))
                    require(shell(guest, "getenforce").strip() == "Enforcing", "absence subcase must enforce SELinux")
                finally:
                    probe.close()
            finally:
                guest_tools.check_color_crashes(guest, primary_failed=sys.exc_info()[0] is not None)
    print("PASS rooted absence subcase: eSpeak NG removed for user 0 under enforcing SELinux", flush=True)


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
        check_absent_package(options, adb)
        with tempfile.TemporaryDirectory(prefix="android-speech-", dir=options.work_dir) as directory:
            private = Path(directory)
            with boot(options, adb, private, "first") as (guest, first_log):
                install_probe(guest, options.probe_apk)
                probe = Probe(guest, private / "instrumentation.log")
                try:
                    require(probe.await_reply(0, 18)["verdict"] == "READY", "probe did not become ready")
                    first_espeak = rows(guest, probe, first_log)
                finally:
                    probe.close()
                    guest_tools.check_color_crashes(guest, primary_failed=sys.exc_info()[0] is not None)
                talkback(guest, True)
                # This credential exists only on the disposable test disk. The second boot never enters it.
                require("set" in shell(guest, "locksettings set-pin 4368"), "could not arm Direct Boot test")
                shell(guest, "sync")
            with boot(options, adb, private, "locked", locked=True) as (guest, locked_log):
                try:
                    require(user_locked(guest),
                            "user was already unlocked at start of TalkBack Direct Boot row")
                    pids = speech_from_talkback(guest, locked_log, locked=True)
                    require(user_locked(guest),
                            "user unlocked during the TalkBack Direct Boot row")
                    require(process_context(guest, ENGINE).split(":")[2] == "kernarium_speech", "wrong Direct Boot domain")
                    end = locked_log.mark("locked-row-end")
                    check_talkback_switches(locked_log, 0, end, pids)
                    print("PASS 5 TalkBack spoke before first unlock", flush=True)
                    locked_espeak = process_context(guest, ESPEAK)
                finally:
                    guest_tools.check_color_crashes(guest, primary_failed=sys.exc_info()[0] is not None)
            check_logs(first_log, first_espeak)
            check_logs(locked_log, locked_espeak)
            print("PASS 9 no SELinux denials in either complete unrooted capture", flush=True)
    except (Failure, root_tools.Failure, boot_android.LauncherError,
            subprocess.SubprocessError, OSError, ValueError, ET.ParseError) as exc:
        print(f"FAIL Android speech proof: {exc}", file=sys.stderr)
        return 1
    print("PASS Android speech proof")
    return 0


if __name__ == "__main__":
    sys.exit(main())
