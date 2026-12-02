#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Run the guest's frame encoder, decoder and eligibility guards on the build host."""

from __future__ import annotations

import argparse
import os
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
    parser.add_argument("--fixture", type=Path, default=Path(os.environ.get("UML_CLIPBOARD_GOLDEN_FIXTURE", FIXTURE)))
    parser.add_argument("--mutant", choices=(*MUTANTS, "relay-length"))
    args = parser.parse_args()

    clang = shutil.which("clang++")
    java = shutil.which("java")
    javac = shutil.which("javac")
    if not clang or not java or not javac:
        print("SKIP clipboard guest checks require clang++ and a JDK")
        return 77
    probe = subprocess.run([javac, "-version"], stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=10, check=False)
    version = probe.stdout.split()
    if probe.returncode or len(version) < 2 or int(version[1].split(".")[0]) < 17:
        print("SKIP clipboard guest checks require JDK 17 or newer")
        return 77

    with tempfile.TemporaryDirectory(prefix="clipboard-guest-") as directory:
        work = Path(directory)
        if args.mutant not in MUTANTS:
            header = RELAY
            if args.mutant == "relay-length":
                header = work
                code = (RELAY / "frame.hpp").read_text()
                (work / "frame.hpp").write_text(code.replace(" || length > profile_.maximum - 4", ""))
            relay = work / "relay_frame_test"
            compile_or_apply([clang, "-std=c++20", "-Wall", "-Wextra", "-Werror", "-I", str(header),
                              str(HARNESS / "relay_frame_test.cpp"), "-o", str(relay)], work)
            outcome = run_bounded([str(relay)], work)
            if outcome or args.mutant:
                return outcome
        topic, = ROUTE.glob("Clipboard-bridge-the-eligible-foreground-user-in-system_server.patch")
        source = Path("services/core/java/com/android/server/clipboard")
        paths = [source / f"KernariumClipboard{name}.java" for name in ("Wire", "Eligibility")]
        compile_or_apply(["git", "apply", *(f"--include={path}" for path in paths), str(topic)], work)
        if args.mutant in MUTANTS:
            guard = work / paths[1]
            before, after = MUTANTS[args.mutant]
            code = guard.read_text()
            if code.count(before) != 1:
                raise RuntimeError(f"clipboard mutant {args.mutant} is missing its mutation site")
            guard.write_text(code.replace(before, after))
        compile_or_apply([javac, "-J-Xmx256m", "--release", "17", "-d", str(work), *map(str, paths),
                          str(HARNESS / "ClipboardWireTest.java")], work)
        command = [java, "-Xmx128m", "-cp", str(work), "com.android.server.clipboard.ClipboardWireTest"]
        if args.mutant:
            command += ["--guard", args.mutant]
        elif args.fixture.is_file():
            command.append(str(args.fixture.resolve()))
        else:
            print("Golden fixture absent. Pass --fixture to check the published host contract.", flush=True)
        return run_bounded(command, work)


if __name__ == "__main__":
    raise SystemExit(main())
