# SPDX-License-Identifier: GPL-2.0-or-later
"""Best-effort stack evidence from a launcher owned by an integration row."""

from pathlib import Path
import subprocess
import sys

SAMPLE = "/usr/bin/sample"
SAMPLE_TIMEOUT = 8


def sample_launcher(process: subprocess.Popen | None, log: Path) -> None:
    """Sample the live child beside its log and include the stack in the row's output."""
    if process is None or process.poll() is not None:
        return
    report = log.with_suffix(".sample.txt")
    try:
        result = subprocess.run(
            [SAMPLE, str(process.pid), "1", "-file", str(report)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=SAMPLE_TIMEOUT,
            check=False,
        )
        if result.returncode == 0:
            # Some runners remove their scratch directories on failure. Keep the call graph
            # with the failure output as well, without the binary image paths.
            text = report.read_text(errors="replace")
            stack = text.partition("Call graph:")[2].partition("Binary Images:")[0].strip()
            print(f"{report.name}: launcher call graph\n{stack}", file=sys.stderr)
        else:
            print(f"{report.name}: sample exited with status {result.returncode}", file=sys.stderr)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(f"{report.name}: sample unavailable ({type(error).__name__})", file=sys.stderr)
