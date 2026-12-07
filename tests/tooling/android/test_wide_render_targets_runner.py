#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The 10-bit and half-float runner's reading of what the image's check prints.

run_android_wide_render_targets.py runs kernarium_wide_render_targets in an
Android guest, reads its lines and judges the screen at each of its compose
rows. The fixtures in wide_render_targets_output/ are the tool's output as
guests printed it, each with the exit marker the runner's shell wrapper
appends: an image that offers both formats, a guest that offers neither and the
8-bit control run. They hold the lines alone, so they prove the reading of the
lines and not the screen. Every way a run can be wrong is a failure of the
runner and not a pass; the screen's judgment, the frame it is read from and the
line-by-line exchange with the tool are checked against a frame, a display
server and a tool made here.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import contextlib
import importlib.util
import io
from pathlib import Path
import socket
import struct
import sys
import threading
import time
import unittest

HERE = Path(__file__).resolve().parent
SCRIPT = HERE.parents[1] / "integration/android/run_android_wide_render_targets.py"
FIXTURES = HERE / "wide_render_targets_output"
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("run_android_wide_render_targets", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
# Dataclasses resolve their annotations through sys.modules.
sys.modules[SPEC.name] = runner
SPEC.loader.exec_module(runner)

ROWS = 30
FAILING_WITHHELD = 20
SUMMARY = f"PASS: {ROWS} rows, 0 failed\n"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def good_screens(report) -> dict[str, str]:
    return {showing.row: "" for showing in report.showing}


def problems(text: str, screens: dict[str, str] | None = None) -> list[str]:
    report = runner.parse(text)
    return runner.evaluate(report, good_screens(report) if screens is None else screens)


def replacing(text: str, prefix: str, new: str) -> str:
    """The output with the one line that starts with `prefix` replaced (removed when `new` is empty)."""
    lines = text.splitlines(keepends=True)
    index, = [number for number, line in enumerate(lines) if line.startswith(prefix)]
    lines[index] = new
    return "".join(lines)


def frame_of(width: int, height: int, colours) -> bytearray:
    """A BGRX frame with the runner's patches, side by side, on every line."""
    line = bytearray()
    for x in range(width):
        red, green, blue = colours[min(x * len(colours) // width, len(colours) - 1)]
        line += bytes((blue, green, red, 0))
    return line * height


class OutputTests(unittest.TestCase):
    def test_a_guest_that_offers_both_formats_passes(self) -> None:
        report = runner.parse(fixture("with-formats.txt"))
        self.assertEqual([name for _, name, _ in report.rows], runner.required_rows())
        self.assertEqual(len(runner.required_rows()), ROWS)
        self.assertEqual([showing.row for showing in report.showing],
                         [name for name in runner.required_rows() if name.endswith("-compose")])
        self.assertEqual(report.showing[0], runner.Showing("egl-rgba1010102-compose", 720, 1280, 200, 100))
        self.assertEqual(report.final, ("PASS", ROWS, 0))
        self.assertEqual(report.exit_status, 0)
        self.assertEqual(runner.evaluate(report, good_screens(report)), [])

    def test_a_guest_that_offers_neither_fails_every_row_of_the_formats(self) -> None:
        found = problems(fixture("without-formats.txt"))
        self.assertIn("the last line says FAIL", found)
        failing = [name for name in runner.required_rows() if runner.withheld_reason(name) is not None]
        self.assertEqual(len(failing), FAILING_WITHHELD)
        for name in failing:
            self.assertTrue(any(problem.startswith(f"{name} FAIL: ") for problem in found), name)

    def test_the_control_run_is_not_a_proof(self) -> None:
        found = problems(fixture("control.txt"))
        self.assertIn("the row egl-rgba16f-draw has no line", found)
        self.assertTrue(any(problem.startswith("rows the runner does not know: egl-rgba8888-clear")
                            for problem in found), found)

    def test_a_failed_row_under_a_passing_summary(self) -> None:
        text = replacing(fixture("with-formats.txt"), "PASS vulkan-rgba16f-draw:",
                         "FAIL vulkan-rgba16f-draw: case 2 read 1; format 97\n")
        found = problems(text)
        self.assertIn("vulkan-rgba16f-draw FAIL: case 2 read 1; format 97", found)
        self.assertTrue(any(f"the last line counts {ROWS} rows and 0 failed" in problem for problem in found))

    def test_a_passing_summary_that_counts_failures(self) -> None:
        text = replacing(fixture("with-formats.txt"), "PASS vulkan-rgba16f-draw:",
                         "FAIL vulkan-rgba16f-draw: case 2 read 1; format 97\n")
        text = text.replace(SUMMARY, f"PASS: {ROWS} rows, 1 failed\n")
        self.assertIn("the last line says PASS with 1 rows failed", problems(text))

    def test_a_config_row_that_failed(self) -> None:
        text = replacing(fixture("with-formats.txt"), "PASS config-first-rgb888:",
                         "FAIL config-first-rgb888: the first config's native visual is not 2\n")
        self.assertIn("config-first-rgb888 FAIL: the first config's native visual is not 2", problems(text))
        self.assertIn("the row config-attributes-rgba16f has no line",
                      problems(replacing(fixture("with-formats.txt"), "PASS config-attributes-rgba16f:", "")))

    def test_a_missing_and_a_repeated_row(self) -> None:
        text = fixture("with-formats.txt")
        self.assertIn("the row egl-rgba16f-sample has no line",
                      problems(replacing(text, "PASS egl-rgba16f-sample:", "")))
        row = next(line for line in text.splitlines(keepends=True) if line.startswith("PASS egl-rgba16f-sample:"))
        self.assertIn("egl-rgba16f-sample was printed 2 times",
                      problems(replacing(text, "PASS egl-rgba16f-sample:", row + row)))

    def test_the_exit_status_must_match(self) -> None:
        text = fixture("with-formats.txt")
        self.assertIn("the tool exited 1 but its last line says PASS",
                      problems(replacing(text, runner.EXIT_MARKER, f"{runner.EXIT_MARKER}1\n")))
        self.assertIn("the exit status of the tool was not read", problems(replacing(text, runner.EXIT_MARKER, "")))

    def test_a_tool_that_did_not_finish(self) -> None:
        text = replacing(fixture("with-formats.txt"), "PASS: ", "")
        self.assertEqual(problems(text), ["the tool printed no last line (it did not finish)"])

    def test_a_line_that_is_none_of_the_tools(self) -> None:
        text = fixture("with-formats.txt")
        for broken in ("Segmentation fault\n" + text, text + "PASS egl-rgba16f-sample: again\n",
                       text.replace(SUMMARY, SUMMARY + "one more\n"),
                       replacing(text, runner.EXIT_MARKER, f"{runner.EXIT_MARKER}\n")):
            with self.subTest(broken=broken[:30]), self.assertRaises(runner.Failure):
                runner.parse(broken)

    def test_a_compose_row_needs_its_screen(self) -> None:
        text = fixture("with-formats.txt")
        screens = good_screens(runner.parse(text))
        self.assertIn("egl-rgba16f-compose: patch 0 is black",
                      problems(text, {**screens, "egl-rgba16f-compose": "patch 0 is black"}))
        del screens["vulkan-rgba16f-compose"]
        self.assertIn("vulkan-rgba16f-compose: the screen was not read", problems(text, screens))
        self.assertIn("vulkan-rgba16f-compose passed without showing its window",
                      problems(replacing(text, "SHOWING vulkan-rgba16f-compose", "")))


class WithheldTests(unittest.TestCase):
    """The run on a host that cannot render to the two formats: the guest offers neither, for that reason."""

    def evaluate(self, text: str) -> list[str]:
        return runner.evaluate_withheld(runner.parse(text))

    def test_a_guest_that_offers_neither(self) -> None:
        self.assertEqual(self.evaluate(fixture("without-formats.txt")), [])

    def test_a_guest_that_still_offers_them(self) -> None:
        found = self.evaluate(fixture("with-formats.txt"))
        self.assertIn("egl-rgba16f-clear passed on a host that cannot render to its format", found)
        self.assertIn("vulkan-rgba16f-compose showed a window", found)

    def test_a_row_that_failed_for_another_reason(self) -> None:
        for row, seen in (
                ("vulkan-rgba16f-sample", "Vulkan does not start: no device"),
                # An allocation that failed although the allocator supports the buffer, or any buffer at all fails.
                ("vulkan-rgba16f-sample", "AHardwareBuffer_allocate returned -12 (isSupported 1, RGBA_8888 1); format 97"),
                ("vulkan-rgba16f-clear", "AHardwareBuffer_allocate returned -12 (isSupported 0, RGBA_8888 0); format 97"),
                # A surface that was not asked completely, or not at all.
                ("vulkan-rgba16f-compose", "queue family 0 does not present to the surface; format 97"),
                ("vulkan-rgba16f-compose",
                 "vkGetPhysicalDeviceSurfaceFormatsKHR returned 5 after 64 formats; format 97"),
                ("vulkan-rgba16f-compose",
                 "the surface does not offer RGBA_8888 for sRGB among 0 formats; format 97"),
                ("vulkan-rgba16f-compose",
                 "the surface does not offer format 64 for sRGB among 3 formats; format 97"),
                ("egl-rgba16f-clear", "no config of 16/16/16/16 among 1 (EGL_EXT_pixel_format_float not advertised)"),
                ("config-attributes-rgba16f", "no config of visual 43")):
            with self.subTest(row=row, seen=seen):
                text = replacing(fixture("without-formats.txt"), f"FAIL {row}:", f"FAIL {row}: {seen}\n")
                self.assertEqual(self.evaluate(text), [f"{row} failed for another reason: {seen}"])

    def test_a_config_an_ordinary_request_gets_must_pass(self) -> None:
        text = replacing(fixture("without-formats.txt"), "PASS config-first-hwui:",
                         "FAIL config-first-hwui: no config: EGL error 0x3000\n")
        text = text.replace(f"FAIL: {ROWS} rows, {FAILING_WITHHELD} failed",
                            f"FAIL: {ROWS} rows, {FAILING_WITHHELD + 1} failed")
        self.assertIn("config-first-hwui FAIL: no config: EGL error 0x3000", self.evaluate(text))

    def test_the_summary_and_the_status_are_those_of_the_withheld_run(self) -> None:
        text = fixture("without-formats.txt")
        passing = text.replace(f"FAIL: {ROWS} rows, {FAILING_WITHHELD} failed",
                               f"PASS: {ROWS} rows, {FAILING_WITHHELD} failed").replace(
            f"{runner.EXIT_MARKER}1", f"{runner.EXIT_MARKER}0")
        found = self.evaluate(passing)
        self.assertIn(f"the last line says PASS with {FAILING_WITHHELD} rows failed", found)
        self.assertIn(f"the last line is not FAIL: {ROWS} rows, {FAILING_WITHHELD} failed", found)
        self.assertIn("the tool exited 0, not 1", found)
        self.assertIn("the tool exited 139, not 1",
                      self.evaluate(text.replace(f"{runner.EXIT_MARKER}1", f"{runner.EXIT_MARKER}139")))

    def test_a_missing_row_and_an_unfinished_run(self) -> None:
        text = fixture("without-formats.txt")
        self.assertIn("the row egl-rgba16f-draw has no line",
                      self.evaluate(replacing(text, "FAIL egl-rgba16f-draw:", "")))
        self.assertEqual(self.evaluate(replacing(text, f"FAIL: {ROWS} rows", "")),
                         ["the tool printed no last line (it did not finish)"])


class ScreenTests(unittest.TestCase):
    WIDTH, HEIGHT = 120, 320

    def showing(self) -> object:
        return runner.Showing("egl-rgba16f-compose", self.WIDTH, self.HEIGHT, 200, 100)

    def judge(self, colours, row: str = "egl-rgba1010102-compose") -> str:
        showing = runner.Showing(row, self.WIDTH, self.HEIGHT, 200, 100)
        return runner.judge_screen(showing, self.WIDTH, self.HEIGHT,
                                   bytes(frame_of(self.WIDTH, self.HEIGHT, colours)))

    def test_the_patches_within_one_code(self) -> None:
        self.assertEqual(self.judge(runner.PATCHES), "")
        near = [tuple(max(0, channel - 1) for channel in colour) for colour in runner.PATCHES]
        self.assertEqual(self.judge(near), "")

    def test_a_wrong_patch(self) -> None:
        colours = list(runner.PATCHES)
        colours[3] = (126, 128, 128)
        self.assertEqual(self.judge(colours), "patch 3 is (126, 128, 128), not (128, 128, 128)")
        # Red and blue the other way round.
        self.assertIn("patch 0 is (255, 128, 0)", self.judge([colour[::-1] for colour in runner.PATCHES]))

    def test_the_screen_of_the_row_before_is_not_the_rows_own(self) -> None:
        self.assertEqual(runner.COMPOSE_ROWS, tuple(
            showing.row for showing in runner.parse(fixture("with-formats.txt")).showing))
        for before, row in zip(runner.COMPOSE_ROWS, runner.COMPOSE_ROWS[1:]):
            with self.subTest(row=row):
                self.assertEqual(self.judge(runner.patches_of(row), row), "")
                self.assertNotEqual(self.judge(runner.patches_of(before), row), "")
        self.assertEqual(len({runner.patches_of(row) for row in runner.COMPOSE_ROWS}), len(runner.COMPOSE_ROWS))

    def test_a_screen_of_another_size(self) -> None:
        frame = bytes(self.WIDTH * self.HEIGHT * 4)
        self.assertIn("the screen is 320x120", runner.judge_screen(self.showing(), 320, 120, frame))
        low = runner.Showing("egl-rgba16f-compose", self.WIDTH, 100, 200, 100)
        self.assertIn("do not reach the patches", runner.judge_screen(low, self.WIDTH, 100, frame))

    def test_a_frame_is_put_together_from_the_display_servers_rectangles(self) -> None:
        width, height = 12, 4
        frame = frame_of(width, height, runner.PATCHES)
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        asked: list[bytes] = []

        def serve() -> None:
            connection, _ = listener.accept()
            with connection:
                def read(count: int) -> bytes:
                    return runner.rfb.read_exactly(connection, count)

                connection.sendall(b"RFB 003.008\n")
                read(12)
                connection.sendall(b"\x01\x01")
                read(1)
                connection.sendall(struct.pack(">I", 0))
                read(1)
                connection.sendall(struct.pack(">HH", width, height) + bytes(16) + struct.pack(">I", 0))
                asked.append(read(20 + 8 + 10))
                # A bell and a clipboard text first, then the frame in two rectangles, bottom half first.
                connection.sendall(b"\x02" + b"\x03\x00\x00\x00" + struct.pack(">I", 2) + b"hi")
                half = width * 2 * 4
                for top, data in ((2, frame[half:]), (0, frame[:half])):
                    connection.sendall(struct.pack(">BxH", 0, 1) + struct.pack(">HHHHi", 0, top, width, 2, 0) + data)

        server = threading.Thread(target=serve, daemon=True)
        server.start()
        got = runner.grab_screen(listener.getsockname()[1], seconds=10)
        server.join(timeout=10)
        self.assertEqual(got, (width, height, bytes(frame)))
        # SetPixelFormat, SetEncodings (raw alone) and a request for the whole frame.
        self.assertEqual(asked[0][20:28], struct.pack(">BxHi", 2, 1, 0))
        self.assertEqual(asked[0][28:], struct.pack(">BBHHHH", 3, 0, 0, 0, width, height))

    def serve_slowly(self, greet: bytes, then: list[bytes]) -> int:
        """A display server that sends `greet`, then each of `then` 50 ms apart until the client goes; its port."""
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)

        def serve() -> None:
            connection, _ = listener.accept()
            with connection, contextlib.suppress(OSError):
                connection.sendall(greet)
                for chunk in then:
                    time.sleep(0.05)
                    connection.sendall(chunk)

        threading.Thread(target=serve, daemon=True).start()
        return listener.getsockname()[1]

    def test_a_display_server_that_never_sends_a_frame_is_left_at_the_deadline(self) -> None:
        handshake = (b"RFB 003.008\n" + b"\x01\x01" + struct.pack(">I", 0)
                     + struct.pack(">HH", 4, 4) + bytes(16) + struct.pack(">I", 0))
        for case, greet, then in (("bells after the handshake", handshake, [b"\x02"] * 100),
                                  ("a handshake a byte at a time", b"", [bytes([byte]) for byte in handshake])):
            with self.subTest(case=case):
                port = self.serve_slowly(greet, then)
                started = time.monotonic()
                with self.assertRaisesRegex(runner.rfb.RfbError, "no whole frame within 1 s"):
                    runner.grab_screen(port, seconds=1)
                self.assertLess(time.monotonic() - started, 5)


# A tool that waits for the answer to its SHOWING line, as the image's does, and says what it was answered.
FAKE_TOOL = """
import sys
print("SHOWING egl-rgba16f-compose 120x320 patches 200 100", flush=True)
answer = sys.stdin.readline()
print("PASS egl-rgba16f-compose: answered %r" % answer, flush=True)
print("PASS: 1 rows, 0 failed")
print("kernarium-exit=0")
raise SystemExit(int(sys.argv[1]))
"""


# A tool that shows a SHOWING line after the given seconds, takes the answer and then never finishes.
LATE_TOOL = """
import sys, time
time.sleep(float(sys.argv[1]))
print("SHOWING egl-rgba16f-compose 120x320 patches 200 100", flush=True)
sys.stdin.readline()
time.sleep(60)
"""


def unused_port() -> int:
    """A loopback port with nothing listening: the display is unavailable."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class ExchangeTests(unittest.TestCase):
    def run_fake(self, status: int = 0, source: str = FAKE_TOOL, seconds: float = 30):
        seen: list[str] = []

        def screen(showing, deadline: float) -> str:
            seen.append(showing.row)
            return ""

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            report, screens = runner.run_tool([sys.executable, "-B", "-c", source, str(status)], screen, seconds)
        return report, screens, seen

    def test_the_screen_is_read_before_the_tool_goes_on(self) -> None:
        report, screens, seen = self.run_fake()
        self.assertEqual(seen, ["egl-rgba16f-compose"])
        self.assertEqual(screens, {"egl-rgba16f-compose": ""})
        self.assertEqual(report.rows, [("PASS", "egl-rgba16f-compose", "answered '\\n'")])
        self.assertEqual(report.exit_status, 0)

    def test_the_screen_is_given_the_tools_deadline(self) -> None:
        budgets: list[float] = []

        def screen(showing, deadline: float) -> str:
            budgets.append(deadline - time.monotonic())
            return ""

        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            runner.run_tool([sys.executable, "-B", "-c", FAKE_TOOL, "0"], screen, 30)
        (budget,) = budgets
        self.assertTrue(0 < budget <= 30, budget)

    def test_a_late_showing_is_read_only_until_the_tools_deadline(self) -> None:
        # The screen's own bound is long and the display is gone: only the tool's deadline can end the read.
        port = unused_port()

        def screen(showing, deadline: float) -> str:
            return runner.read_screen(showing, port, seconds=20, tool_deadline=deadline)

        started = time.monotonic()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(runner.Failure, "did not finish within 3 s"):
                runner.run_tool([sys.executable, "-B", "-c", LATE_TOOL, "2.5"], screen, 3)
        self.assertLess(time.monotonic() - started, 3 + 1.5)

    def test_a_retry_does_not_sleep_past_the_deadline(self) -> None:
        showing = runner.Showing("egl-rgba16f-compose", 120, 320, 200, 100)
        started = time.monotonic()
        problem = runner.read_screen(showing, unused_port(), seconds=1)
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertIn("no frame from the VNC display", problem)

    def test_a_failing_adb(self) -> None:
        with self.assertRaisesRegex(runner.Failure, "adb shell exited 3"):
            self.run_fake(status=3)

    def test_a_tool_that_hangs(self) -> None:
        with self.assertRaisesRegex(runner.Failure, "did not finish within 1 s"):
            self.run_fake(source="import time; time.sleep(60)", seconds=1)


if __name__ == "__main__":
    unittest.main()
