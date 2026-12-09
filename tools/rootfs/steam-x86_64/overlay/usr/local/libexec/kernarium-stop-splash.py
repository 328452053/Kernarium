#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Wait for the early splash to release DRM before starting Gamescope."""

from __future__ import annotations

import os
from pathlib import Path
import select
import signal


def main() -> None:
    Path("/run/kernarium-stop-splash").touch()
    try:
        pid = int(Path("/run/kernarium-splash.pid").read_text())
        # Open before checking the command line so a recycled PID cannot
        # redirect the signal to another process.
        splash = os.pidfd_open(pid)
    except (FileNotFoundError, ProcessLookupError):
        return

    try:
        try:
            arguments = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
        # Gone before the open, or between the open and the read.
        except (FileNotFoundError, ProcessLookupError):
            return
        if arguments[:2] != [b"/usr/local/libexec/kernarium-screen", b"--framebuffer"]:
            return

        exited = select.poll()
        exited.register(splash, select.POLLIN)
        if exited.poll(10_000):
            return

        try:
            signal.pidfd_send_signal(splash, signal.SIGKILL)
        except ProcessLookupError:
            return
        # Exit readiness follows file cleanup, which releases DRM master.
        if not exited.poll(5_000):
            raise SystemExit("Kernarium splash did not release the display after SIGKILL")
    finally:
        os.close(splash)


if __name__ == "__main__":
    main()
