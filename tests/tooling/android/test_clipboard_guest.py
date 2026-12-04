#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the guest monitor and relay framing against host-side platform fakes."""

from __future__ import annotations

import argparse
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
ROUTE = ROOT / "android/lineage-24/patches/projects/p0007/series"
RELAY = ROOT / "android/lineage-24/overlay/clipboard"
HARNESS = HERE / "clipboard"
FIXTURE = ROOT / "tests/unit/andarium/fixtures/clipboard-golden-frames.txt"
MUTANTS = {
    "stamp": ("return atUse(cached, live);", "return cached;"),
    "set": ("int eligibility = atUse(cached, live);", "int eligibility = cached;"),
    "unlock": ("return cached == ELIGIBLE ? live : cached;", "return live;"),
}


MONITOR_SCENARIOS = ("reader", "disconnect", "broken-pipe", "partial-start", "hook", "setup", "setup-revoked",
                     "release", "coalesced", "off", "on", "switch")
MONITOR_MUTANTS = {
    "reader-close": ("disconnect", "monitor",
                     "} finally {\n                mEvents.post(() -> reset(this));\n            }\n        }\n\n"
                     "        private void write()",
                     "} finally {\n                closeFd(mFd);\n                mEvents.post(() -> reset(this));\n"
                     "            }\n        }\n\n        private void write()"),
    "partial-start": ("partial-start", "monitor",
                      "} catch (RuntimeException | Error failure) {\n                --mIoThreads;",
                      "} catch (RuntimeException | Error failure) {"),
    "hook": ("hook", "bindings", "mKernariumMonitor.changed(clipboard.userId, token);", ""),
    "setup-read": ("setup", "monitor", "liveEligibility(mUser, mSetup)",
                   "liveEligibility(mUser, readSetup(mUser))"),
    "setup-stale": ("setup-revoked", "monitor",
                    "return complete && generation != 0\n                    && generation == KernariumClipboardSetup.generation();",
                    "return complete;"),
    "release": ("release", "monitor", "queue(report(release, RELEASE));", ""),
    "ordered-lock": ("release", "monitor", "mEvents::post, this::refreshEligibility",
                     "mEvents::post, ignored -> refreshEligibility()"),
    "coalesced": ("coalesced", "monitor", "if (eligibility == ELIGIBLE && mReleasePending",
                  "if (changed && eligibility == ELIGIBLE && mReleasePending"),
    "off-reservation": ("off", "bindings", "mKernariumMonitor != null && KernariumClipboardMonitor.SOURCE",
                        "KernariumClipboardMonitor.SOURCE"),
    "off-trust": ("off", "bindings", ": Set.of(SHELL_PACKAGE, SYSTEMUI_PACKAGE);",
                  ': Set.of(SHELL_PACKAGE, SYSTEMUI_PACKAGE, "android");'),
    "switch-retry": ("switch", "monitor", "mEvents.postDelayed(() -> completeSwitch(user, session,",
                     "if (delay < 1000) mEvents.postDelayed(() -> completeSwitch(user, session,"),
}
RELAY_MUTANTS = {
    "relay-length": (" || length > profile_.maximum - 4", ""),
    "relay-hangup": ("if (monitorClosed != hostClosed)", "if (!monitorClosed && !hostClosed)"),
}


def mutate(code: str, before: str, after: str) -> str:
    if code.count(before) != 1:
        raise RuntimeError(f"clipboard mutant is missing its unique site: {before!r}")
    return code.replace(before, after)


def patched_fragments(topic: Path, name: str) -> str:
    """Get the new side of one file's hunks for the two framework integration excerpts."""
    for section in topic.read_text().split("\ndiff --git ")[1:]:
        header, _, patch = section.partition("\n")
        if header.endswith("/" + name):
            return "\n".join(line[1:] for line in patch.splitlines()
                             if line.startswith(("+", " ")) and not line.startswith("+++"))
    raise RuntimeError(f"clipboard patch has no hunks for {name}")


def clipboard_bindings(topic: Path) -> str:
    """Keep the actual service hook and attribution decisions in the host harness."""
    service = patched_fragments(topic, "ClipboardService.java")
    systemui = patched_fragments(topic, "ClipboardListener.java")
    start = service.index("clipboard.primaryClip = clip;")
    hook = service[start:service.index("clipboard.mNotifiedUids.clear();", start)]
    start = service.index("// SystemUI trusts this attribution")
    reservation = service[start:service.index("if (clip == null ||", start)]
    start = systemui.index("static final Set<String> ALLOWED_PACKAGES")
    allowed = systemui[start:systemui.index(";", start) + 1]
    enabled, = re.findall(r'mKernariumMonitor = (.*SystemProperties.get\("[^"]+"\)\))', service)
    return f"""
package com.android.server.clipboard;
import static com.android.server.clipboard.ClipboardPlatformFake.*;
import com.android.server.clipboard.ClipboardPlatformFake.Process;
import java.util.Set;
final class ClipboardBindings {{
    private static final int DEVICE_ID_DEFAULT = 0;
    private final KernariumClipboardMonitor mKernariumMonitor;
    ClipboardBindings(KernariumClipboardMonitor monitor) {{
        mKernariumMonitor = {enabled} ? monitor : null;
    }}
    static final class Clipboard {{
        final int userId;
        final int deviceId;
        ClipData primaryClip;
        Clipboard(int userId, int deviceId) {{
            this.userId = userId;
            this.deviceId = deviceId;
        }}
    }}
    void mutate(Clipboard clipboard, ClipData clip, KernariumClipboardMonitor.Token token) {{
        {hook}
    }}
    void reserve(String sourcePackage) {{
        {reservation}
    }}
    static final class SystemUi {{
        private static final String SHELL_PACKAGE = "com.android.shell";
        private static final String SYSTEMUI_PACKAGE = "com.android.systemui";
        {allowed}
    }}
}}
"""


def javac_major(javac: str) -> int | None:
    """The major version of this javac, or None for the macOS stub of a host with no JDK installed.

    Any other javac that cannot say fails the run: only a JDK known to be old, or none at all, skips."""
    try:
        probe = subprocess.run([javac, "-version"], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise SystemExit(f"{javac} -version could not be run: {error}")
    # JDK 8 prints the version on stderr, later ones on stdout; a JAVA_TOOL_OPTIONS notice may come first.
    text = probe.stdout + probe.stderr
    if probe.returncode == 1 and "Unable to locate a Java Runtime" in text:
        return None
    found = re.search(r"^javac\s+(\d+)(?:\.(\d+))?", text, re.MULTILINE)
    if probe.returncode or not found:
        raise SystemExit(f"{javac} -version failed (status {probe.returncode}) or gave no version:\n{text}")
    major, minor = int(found.group(1)), int(found.group(2) or 0)
    # JDK 8 and older number themselves 1.x.
    return minor if major == 1 else major


def compile_or_apply(command: list[str], work: Path) -> None:
    subprocess.run(command, cwd=work, stdin=subprocess.DEVNULL, check=True, timeout=45)


def run_bounded(command: list[str], work: Path) -> int:
    # This runs only the test program. A hostile length mutant must also stay within the RSS bound.
    deadline = time.monotonic() + 15
    peak = 0
    with subprocess.Popen(command, cwd=work, stdin=subprocess.DEVNULL) as child:
        while child.poll() is None:
            rss = subprocess.run(["ps", "-o", "rss=", "-p", str(child.pid)], stdin=subprocess.DEVNULL,
                                 capture_output=True, text=True, timeout=2, check=False).stdout.strip()
            if rss:
                peak = max(peak, int(rss))
            if peak > 512 * 1024 or time.monotonic() > deadline:
                child.kill()
                raise RuntimeError("clipboard test exceeded its time or memory limit")
            time.sleep(0.2)
    print(f"clipboard test peak sampled RSS: {peak} KiB", flush=True)
    return child.returncode


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    parser.add_argument("--mutant", choices=(*MUTANTS, *MONITOR_MUTANTS, *RELAY_MUTANTS))
    parser.add_argument("--scenario", choices=MONITOR_SCENARIOS)
    parser.add_argument("--topic", type=Path,
                        default=ROUTE / "Clipboard-bridge-the-eligible-foreground-user-in-system_server.patch")
    args = parser.parse_args()

    clang = shutil.which("clang++")
    java = shutil.which("java")
    javac = shutil.which("javac")
    if not clang or not java or not javac:
        print("SKIP clipboard guest checks require clang++ and a JDK")
        return 77
    major = javac_major(javac)
    if major is None:
        print("SKIP clipboard guest checks require clang++ and a JDK")
        return 77
    if major < 17:
        print("SKIP clipboard guest checks require JDK 17 or newer")
        return 77

    with tempfile.TemporaryDirectory(prefix="clipboard-guest-") as directory:
        work = Path(directory)
        if args.mutant in RELAY_MUTANTS or (not args.mutant and not args.scenario):
            header = RELAY
            if args.mutant:
                header = work
                code = (RELAY / "frame.hpp").read_text()
                (work / "frame.hpp").write_text(mutate(code, *RELAY_MUTANTS[args.mutant]))
            relay = work / "relay_frame_test"
            compile_or_apply([clang, "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I", str(header),
                              str(HARNESS / "relay_frame_test.cpp"), "-o", str(relay)], work)
            outcome = run_bounded([str(relay)], work)
            if outcome or args.mutant:
                return outcome
        topic = args.topic.resolve()
        source = Path("services/core/java/com/android/server/clipboard")
        paths = [source / f"KernariumClipboard{name}.java" for name in ("Wire", "Eligibility", "Monitor")]
        paths.append(Path("core/java/android/provider/KernariumClipboardSetup.java"))
        compile_or_apply(["git", "apply", *(f"--include={path}" for path in paths), str(topic)], work)
        guard = work / paths[1]
        monitor = work / paths[2]
        if args.mutant in MUTANTS:
            guard.write_text(mutate(guard.read_text(), *MUTANTS[args.mutant]))
        scenarios = (args.scenario,) if args.scenario else MONITOR_SCENARIOS
        bindings = clipboard_bindings(topic)
        monitor_source = re.sub(
            r"^import (android\..*|com\.android\.server\.wm\.WindowManagerInternal|java\.io\.FileDescriptor);\n",
            "", monitor.read_text(), flags=re.MULTILINE)
        monitor_source = monitor_source.replace("import java.io.IOException;",
                "import android.provider.KernariumClipboardSetup;\n"
                "import com.android.server.clipboard.ClipboardPlatformFake.*;\n\nimport java.io.IOException;")
        monitor_source = monitor_source.replace("new Thread(", "new IoThread(")
        if args.mutant in MONITOR_MUTANTS:
            scenario, instrument, before, after = MONITOR_MUTANTS[args.mutant]
            scenarios = (scenario,)
            if instrument == "monitor":
                monitor_source = mutate(monitor_source, before, after)
            else:
                bindings = mutate(bindings, before, after)
        monitor.write_text(monitor_source)
        binding = work / "ClipboardBindings.java"
        binding.write_text(bindings)
        compile_or_apply([javac, "-J-Xmx256m", "--release", "17", "-d", str(work), *map(str, paths),
                          str(binding), *(str(HARNESS / name) for name in (
                              "ClipboardWireTest.java", "ClipboardPlatformFake.java", "ClipboardMonitorTest.java"))],
                         work)
        command = [java, "-Xmx128m", "-cp", str(work)]
        if args.mutant in MUTANTS:
            return run_bounded([*command, "com.android.server.clipboard.ClipboardWireTest", "--guard", args.mutant], work)
        if not args.scenario and not args.mutant:
            outcome = run_bounded([*command, "com.android.server.clipboard.ClipboardWireTest",
                                   str(args.fixture.resolve())], work)
            if outcome:
                return outcome
        for scenario in scenarios:
            outcome = run_bounded([*command, "com.android.server.clipboard.ClipboardMonitorTest", scenario], work)
            if outcome:
                return outcome
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
