#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The clipboard guest runner skips, and CTest counts the skip, on a host
without a JDK 17 or newer.

The runner reads the first javac on PATH. A host whose first javac is older
(or absent) must end the run with status 77, and the registered test must
declare 77 a skip: a test whose registration lacks SKIP_RETURN_CODE fails its
suite on such a host instead.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def tool(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def run_runner(runner: Path, tools: Path) -> subprocess.CompletedProcess:
    # PATH holds only the fake tools, so the host's own JDK cannot reach it.
    return subprocess.run(
        [sys.executable, "-B", str(runner)], stdin=subprocess.DEVNULL,
        capture_output=True, text=True, timeout=30, check=False,
        env={"PATH": str(tools), "PYTHONDONTWRITEBYTECODE": "1",
             "TMPDIR": tempfile.gettempdir()})


def expect_skip(runner: Path, tools: Path, reason: str, label: str) -> None:
    result = run_runner(runner, tools)
    if result.returncode != 77 or reason not in result.stdout:
        raise SystemExit(f"{label}: want status 77 and {reason!r}, got "
                         f"{result.returncode}:\n{result.stdout}{result.stderr}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runner", type=Path, required=True)
    parser.add_argument("--ctest", required=True)
    parser.add_argument("--build-dir", type=Path, required=True)
    parser.add_argument("--test", required=True)
    args = parser.parse_args()

    old_jdk = "SKIP clipboard guest checks require JDK 17 or newer"
    no_tools = "SKIP clipboard guest checks require clang++ and a JDK"
    with tempfile.TemporaryDirectory(prefix="clipboard-skip-") as directory:
        base = Path(directory)

        def tools(name: str, javac: str | None) -> Path:
            path = base / name
            path.mkdir()
            tool(path, "clang++", "exit 1")
            tool(path, "java", "exit 1")
            if javac is not None:
                tool(path, "javac", javac)
            return path

        # A JDK 11 first on PATH, the case that broke other lanes' gates.
        expect_skip(args.runner, tools("jdk11", 'echo "javac 11.0.32"'), old_jdk, "JDK 11")
        # JDK 8 prints its version on stderr and numbers it 1.8.
        expect_skip(args.runner, tools("jdk8", 'echo "javac 1.8.0_292" >&2'), old_jdk, "JDK 8")
        expect_skip(args.runner, tools("jdk16", 'echo "javac 16.0.2"'), old_jdk, "JDK 16")
        expect_skip(args.runner, tools("no-javac", None), no_tools, "no javac")

        # JDK 17 is not a skip: the runner goes on to its checks, which the
        # fake compiler then fails.
        result = run_runner(args.runner, tools("jdk17", 'echo "javac 17.0.2"'))
        if result.returncode == 77 or "SKIP" in result.stdout:
            raise SystemExit(f"JDK 17 must not skip:\n{result.stdout}{result.stderr}")

    # The registration: CTest counts 77 from the runner as a skip.
    listing = subprocess.run(
        [args.ctest, "--test-dir", str(args.build_dir), "-N", "--show-only=json-v1",
         "-R", f"^{args.test}$"],
        stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30, check=True)
    tests = json.loads(listing.stdout)["tests"]
    if [entry["name"] for entry in tests] != [args.test]:
        raise SystemExit(f"{args.test} is not registered exactly once")
    properties = {entry["name"]: entry["value"] for entry in tests[0]["properties"]}
    if str(properties.get("SKIP_RETURN_CODE")) != "77":
        raise SystemExit(f"{args.test} does not declare status 77 a skip: "
                         f"SKIP_RETURN_CODE={properties.get('SKIP_RETURN_CODE')!r}")
    print("clipboard guest runner skips on a missing or old JDK, and CTest counts it")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
