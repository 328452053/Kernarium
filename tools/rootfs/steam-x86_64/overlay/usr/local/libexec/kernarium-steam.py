#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Show real Steam bootstrap progress inside Gamescope until Big Picture maps."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import os
from pathlib import Path
import re
import subprocess
import time


# How long after Big Picture appears its pointer is kept out of Gamescope's parking pixel.
POINTER_SETTLE_SECONDS = 60
# The first start downloads the whole client. Startup times out only after this
# long without Steam's bootstrap log or window making progress.
STALL_SECONDS = 900
# Steam exits within seconds when it cannot reach its servers. The launcher keeps
# its message on screen and starts Steam again this often until the network is up.
OFFLINE_RETRY_SECONDS = 15
OFFLINE_TOKEN = "needs to be online"


def progress(line: str) -> tuple[str, float | None] | None:
    downloaded = re.search(r"Downloading update \(([\d,]+) of ([\d,]+) KB\)", line, re.I)
    if downloaded:
        current, total = (int(value.replace(",", "")) for value in downloaded.groups())
        return (f"Downloading Steam • {current / 1024:.1f} of {total / 1024:.1f} MiB",
                current / total if total else None)
    for token, caption in (
        ("Checking for available updates", "Checking for Steam updates"),
        ("Verifying installation", "Verifying Steam installation"),
        ("Extracting package", "Installing Steam • extracting update"),
        ("Installing update", "Installing Steam update"),
        ("Cleaning up", "Finishing Steam installation"),
        ("Update complete", "Steam is ready • starting Big Picture"),
        ("Fatal", "Steam could not update. Check your connection and restart."),
        (OFFLINE_TOKEN, "Steam needs to be online to update. Check your connection; trying again."),
    ):
        if token.lower() in line.lower():
            return caption, None
    return None


def big_picture_visible() -> bool:
    tree = subprocess.run(["xwininfo", "-root", "-tree"], capture_output=True, text=True, timeout=5)
    for line in tree.stdout.splitlines():
        if "Steam Big Picture Mode" not in line:
            continue
        window = re.search(r"0x[0-9a-f]+", line)
        if window:
            state = subprocess.run(["xwininfo", "-id", window[0]], capture_output=True, text=True, timeout=5)
            if "Map State: IsViewable" in state.stdout:
                return True
    return False


def centre_parked_pointer() -> None:
    """Move the X11 pointer from the screen's last pixel to the middle of the screen.

    Gamescope parks the pointer in that pixel, outside Steam's content window,
    and leaves the X11 input focus on the toplevel. X then delivers keys to the
    window under the pointer, so Big Picture ignores the keyboard until the
    first click. Gamescope parks it again as the windows settle, so this is
    asked repeatedly for a while; a pointer anywhere else is left alone.
    """
    import ctypes

    xlib = ctypes.CDLL("libX11.so.6")
    pointer = ctypes.POINTER
    xlib.XOpenDisplay.restype = ctypes.c_void_p
    xlib.XOpenDisplay.argtypes = [ctypes.c_char_p]
    display = xlib.XOpenDisplay(None)
    if not display:
        return
    try:
        xlib.XDefaultScreen.argtypes = [ctypes.c_void_p]
        xlib.XDisplayWidth.argtypes = xlib.XDisplayHeight.argtypes = [ctypes.c_void_p, ctypes.c_int]
        xlib.XRootWindow.restype = ctypes.c_ulong
        xlib.XRootWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        xlib.XQueryPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong, pointer(ctypes.c_ulong),
                                       pointer(ctypes.c_ulong), pointer(ctypes.c_int), pointer(ctypes.c_int),
                                       pointer(ctypes.c_int), pointer(ctypes.c_int), pointer(ctypes.c_uint)]
        xlib.XWarpPointer.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_int, ctypes.c_int,
                                      ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_int]
        xlib.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        screen = xlib.XDefaultScreen(display)
        root = xlib.XRootWindow(display, screen)
        width, height = xlib.XDisplayWidth(display, screen), xlib.XDisplayHeight(display, screen)
        reply = [ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_int(), ctypes.c_int(),
                 ctypes.c_int(), ctypes.c_int(), ctypes.c_uint()]
        xlib.XQueryPointer(display, root, *(ctypes.byref(value) for value in reply))
        if (reply[2].value, reply[3].value) == (width - 1, height - 1):
            xlib.XWarpPointer(display, 0, root, 0, 0, 0, 0, width // 2, height // 2)
            xlib.XSync(display, 0)
    finally:
        xlib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        xlib.XCloseDisplay(display)


def stop(process: subprocess.Popen) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def is_offline(line: str) -> bool:
    return OFFLINE_TOKEN in line.lower()


def main() -> int:
    steam = Path.home() / ".local/share/Steam"
    state = Path(os.environ["XDG_RUNTIME_DIR"]) / "kernarium-install.status"

    def display(message: str, fraction: float | None = None) -> None:
        staged = state.with_suffix(".new")
        staged.write_text(f"{fraction if fraction is not None else -1}\n{message.replace(chr(10), chr(32))}\n")
        staged.replace(state)

    options = ["-gamepadui"]
    if os.environ.get("KERNARIUM_CEF_VAAPI") == "1":
        # Valve's own client option is what turns on the Chromium features that
        # let its web helper decode video through VA-API in an OpenGL session.
        options.append("-cef-enable-vaapi")

    display("Starting Steam")
    screen = subprocess.Popen(["/usr/local/libexec/kernarium-screen", "--status", str(state)])
    client = None
    log = steam / "logs/bootstrap_log.txt"
    try:
        restarts = 0
        while restarts < 4:
            offset = log.stat().st_size if log.exists() else 0
            updated = False
            offline = False
            client = subprocess.Popen(["/usr/local/bin/steam", *options])
            deadline = time.monotonic() + STALL_SECONDS
            visible = False
            unparked_until = 0.0
            while True:
                if not visible and time.monotonic() >= deadline:
                    display("Steam startup timed out. Check your connection and restart.")
                    stop(client)
                    return 1
                if log.exists():
                    if log.stat().st_size < offset:
                        offset = 0
                    with log.open(errors="replace") as source:
                        source.seek(offset)
                        for line in source:
                            updated |= "Update complete, launching Steam" in line
                            offline |= is_offline(line)
                            change = progress(line)
                            if change:
                                display(*change)
                                deadline = time.monotonic() + STALL_SECONDS
                        offset = source.tell()
                if client.poll() is not None:
                    break
                if not visible and big_picture_visible():
                    visible = True
                    stop(screen)
                    unparked_until = time.monotonic() + POINTER_SETTLE_SECONDS
                if visible and time.monotonic() < unparked_until:
                    try:
                        centre_parked_pointer()
                    except OSError:
                        pass
                time.sleep(0.5)
            if offline and not visible:
                # Steam could not reach its servers: say so, wait, and ask again.
                # Waiting for the network is not a restart request.
                time.sleep(OFFLINE_RETRY_SECONDS)
                continue
            # Steam's bootstrap updater exits after replacing itself. Restart
            # that completed update, but do not override a user's normal Quit.
            # Valve's steam.sh defines 42 as MAGIC_RESTART_EXITCODE. Gamescope
            # does not propagate that child status as its own service status.
            restart = client.returncode == 42 or (client.returncode == 0 and updated and not visible)
            if not restart:
                return client.returncode
            display("Steam updated • starting Big Picture")
            if screen.poll() is not None:
                screen = subprocess.Popen(["/usr/local/libexec/kernarium-screen", "--status", str(state)])
            restarts += 1
        display("Steam repeatedly requested a restart. Please restart the guest.")
        return 1
    finally:
        if client is not None:
            stop(client)
        stop(screen)


if __name__ == "__main__":
    raise SystemExit(main())
