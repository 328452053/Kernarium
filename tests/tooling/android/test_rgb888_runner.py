#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The 24-bit RGB runner's reading of what the image's check prints.

run_android_rgb888_buffers.py runs kernarium_ahb_rgb888 in an Android guest and
reads its lines. The tool and the runner change together: the lines below are
rendered from the tool's own printf formats (taken from its source), the
checks the runner requires are looked up in the tool's source, and every way a
run can be wrong - a failed check, a check that was never printed, a last line
that disagrees with the lines, a tool that did not finish - is a failure of the
runner and not a pass.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import contextlib
import importlib.util
import io
from pathlib import Path
import re
import subprocess
import sys
import unittest

TESTS = Path(__file__).resolve().parents[2]
ROOT = TESTS.parent
TOOL = ROOT / "android/lineage-24/overlay/tools/kernarium_ahb_rgb888.cpp"
SCRIPT = TESTS / "integration/android/run_android_rgb888_buffers.py"
sys.path.insert(0, str(SCRIPT.parent))
SPEC = importlib.util.spec_from_file_location("run_android_rgb888_buffers", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
# Dataclasses resolve their annotations through sys.modules.
sys.modules[SPEC.name] = runner
SPEC.loader.exec_module(runner)

PASS_LINE = 'printf("PASS %s\\n", name);'
FAIL_LINE = 'printf("FAIL %s: %s\\n", name, why[0] ? why : "failed");'
FINAL = "%s: %d checks, %d failed\n"


def string_literals(source: str) -> set[str]:
    return {match.group(1) for match in re.finditer(r'"((?:[^"\\]|\\.)*)"', source)}


def c_formats(source: str) -> list[str]:
    """The format string of every printf call of the source, its literals joined."""
    formats = []
    for call in re.finditer(r"\bprintf\(((?:\s*\"(?:[^\"\\]|\\.)*\")+)", source):
        pieces = re.findall(r'"((?:[^"\\]|\\.)*)"', call.group(1))
        formats.append("".join(pieces).replace("\\n", "\n"))
    return formats


def passing_output() -> list[str]:
    lines = []
    for name in runner.required_checks():
        lines.append(f"PASS {name}\n")
    return lines


def final_line(verdict: str, total: int, failed: int) -> str:
    return FINAL % (verdict, total, failed)


def passing_run(exit_status: int = 0) -> str:
    lines = passing_output()
    lines.append(final_line("PASS", len(lines), 0))
    return "".join(lines) + f"{runner.EXIT_MARKER}{exit_status}\n"


class FormatTests(unittest.TestCase):
    def test_the_runner_reads_the_lines_the_tool_prints(self) -> None:
        source = TOOL.read_text()
        formats = c_formats(source)
        self.assertIn("PASS %s\n", formats)
        self.assertIn("FAIL %s: %s\n", formats)
        self.assertIn(FINAL, formats)
        self.assertIn(PASS_LINE, source)
        self.assertIn(FAIL_LINE, source)
        self.assertTrue(runner.CHECK_LINE.match("PASS supported-240x400"))
        self.assertTrue(runner.CHECK_LINE.match("FAIL upload-241x400: 3 pixels differ"))
        self.assertTrue(runner.FINAL_LINE.match(final_line("FAIL", 36, 2).strip()))
        # A note starts with two spaces and a character (the tool's note()), a check line never does.
        self.assertIn('printf("  ");', source)
        self.assertTrue(runner.NOTE_LINE.match("  described 240x400 layers 1 format 3 usage 0x300 stride 240"))
        self.assertFalse(runner.NOTE_LINE.match("PASS copy-240x400"))

    def test_every_required_check_is_one_the_tool_prints(self) -> None:
        literals = string_literals(TOOL.read_text())
        for check in runner.SIZE_CHECKS:
            # Either a name format of its own ("upload-%ux%u"), or one of the names the tool's loops print with "%s-%ux%u".
            self.assertTrue(f"{check}-%ux%u" in literals or check in literals, check)
        for check in runner.GLOBAL_CHECKS:
            self.assertIn(check, literals)

    def test_the_sizes_are_the_tools(self) -> None:
        source = TOOL.read_text()
        block = re.search(r"constexpr Size kSizes\[\] = \{(.*?)\};", source, re.S)
        self.assertIsNotNone(block)
        sizes = tuple((int(w), int(h)) for w, h in re.findall(r"\{(\d+),\s*(\d+)\}", block.group(1)))
        self.assertEqual(sizes, runner.SIZES)

    def test_the_tool_is_linked_for_android_and_installed(self) -> None:
        blueprint = (ROOT / "android/lineage-24/overlay/tools/Android.bp").read_text()
        block = blueprint[blueprint.index('name: "kernarium_ahb_rgb888"'):]
        block = block[:block.index("\n}")]
        for needle in ('"libEGL"', '"libGLESv3"', '"libnativewindow"', "-Werror", "kernarium_ahb_rgb888.cpp"):
            self.assertIn(needle, block)
        product = (ROOT / "android/lineage-24/overlay/lineage_andarium.mk").read_text()
        self.assertEqual(len(re.findall(r"^PRODUCT_PACKAGES \+= kernarium_ahb_rgb888$", product, re.M)), 1)
        self.assertEqual(len(re.findall(r"^PRODUCT_ARTIFACT_PATH_REQUIREMENT_ALLOWED_LIST \+= "
                                        r"system/bin/kernarium_ahb_rgb888$", product, re.M)), 1)

    def test_the_tool_asks_for_the_format_and_usage_of_the_fix(self) -> None:
        source = TOOL.read_text()
        self.assertIn("AHARDWAREBUFFER_FORMAT_R8G8B8_UNORM", source)
        self.assertIn("AHARDWAREBUFFER_USAGE_GPU_SAMPLED_IMAGE | AHARDWAREBUFFER_USAGE_GPU_FRAMEBUFFER", source)


class ParseTests(unittest.TestCase):
    def test_a_passing_run_is_a_proof(self) -> None:
        report = runner.parse(passing_run())
        self.assertEqual(runner.evaluate(report), [])
        self.assertEqual(report.final, ("PASS", 36, 0))
        self.assertEqual(len(report.checks), 36)
        self.assertEqual(report.exit_status, 0)
        self.assertIn("36 of 36 checks passed (36 required)", runner.summary(report))

    def test_notes_belong_to_the_check_that_follows(self) -> None:
        text = ("  described 240x400 layers 1 format 3 usage 0x300 stride 240\n" + passing_run())
        report = runner.parse(text)
        self.assertEqual(report.checks[0].notes, ["described 240x400 layers 1 format 3 usage 0x300 stride 240"])
        self.assertEqual(runner.evaluate(report), [])

    def test_a_failed_check_is_a_problem_with_its_reason(self) -> None:
        lines = passing_output()
        index = lines.index("PASS alpha-clear-241x400\n")
        lines[index] = "FAIL alpha-clear-241x400: texture (64,128,192,64), renderbuffer (200,100,50,10)\n"
        lines.append(final_line("FAIL", len(lines), 1))
        problems = runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}1\n"))
        self.assertIn("alpha-clear-241x400 FAIL: texture (64,128,192,64), renderbuffer (200,100,50,10)", problems)
        self.assertIn("the last line says FAIL", problems)

    def test_the_old_allocator_fails_in_the_places_it_did(self) -> None:
        """The accepted release: no GPU-only buffer allocates and CPU-only is reported supported."""
        lines = []
        for name in runner.required_checks():
            if name.startswith(("allocated-", "described-")) or name in ("gpu-cpu-refused",):
                lines.append(f"FAIL {name}: AHardwareBuffer_allocate -> -2147483648 (0x80000000)\n"
                             if name.startswith("allocated-") else f"FAIL {name}: no buffer\n")
            else:
                lines.append(f"PASS {name}\n")
        lines.append(final_line("FAIL", len(lines), sum(1 for line in lines if line.startswith("FAIL"))))
        problems = runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}1\n"))
        self.assertTrue(any(problem.startswith("allocated-240x400 FAIL") for problem in problems), problems)

    def test_a_check_that_was_never_printed_is_not_a_proof(self) -> None:
        lines = [line for line in passing_output() if line != "PASS copy-240x320\n"]
        lines.append(final_line("PASS", len(lines), 0))
        problems = runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}0\n"))
        self.assertEqual(problems, ["the check copy-240x320 has no line"])

    def test_a_global_check_is_required_too(self) -> None:
        for name in runner.GLOBAL_CHECKS:
            with self.subTest(check=name):
                lines = [line for line in passing_output() if line != f"PASS {name}\n"]
                lines.append(final_line("PASS", len(lines), 0))
                problems = runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}0\n"))
                self.assertEqual(problems, [f"the check {name} has no line"])

    def test_a_check_printed_twice_or_unknown_is_a_problem(self) -> None:
        lines = passing_output() + ["PASS supported-240x400\n", "PASS invented-check\n"]
        lines.append(final_line("PASS", len(lines), 0))
        problems = runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}0\n"))
        self.assertIn("supported-240x400 was printed 2 times", problems)
        self.assertIn("checks the runner does not know: invented-check", problems)

    def test_the_exit_status_and_the_last_line_must_agree(self) -> None:
        problems = runner.evaluate(runner.parse(passing_run(exit_status=1)))
        self.assertTrue(any("exited 1 but its last line says PASS" in problem for problem in problems), problems)
        text = "".join(passing_output()) + final_line("PASS", 36, 0)
        self.assertIn("the exit status of the tool was not read", runner.evaluate(runner.parse(text)))

    def test_the_counts_of_the_last_line_must_match_the_lines(self) -> None:
        lines = passing_output()
        lines.append(final_line("PASS", 35, 0))
        problems = runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}0\n"))
        self.assertTrue(any("counts 35 checks and 0 failed, the lines hold 36 and 0" in problem
                            for problem in problems), problems)

    def test_a_tool_that_did_not_finish_has_no_proof(self) -> None:
        lines = passing_output()[:20]
        self.assertEqual(runner.evaluate(runner.parse("".join(lines) + f"{runner.EXIT_MARKER}139\n")),
                         ["the tool printed no last line (it did not finish)"])

    def test_a_line_that_is_none_of_the_tools_is_refused(self) -> None:
        for text in ("surprise\n", "PASS: 3 checks\n", "FAIL supported-240x400\n", "pass supported-240x400\n"):
            with self.subTest(text=text), self.assertRaises(runner.Failure):
                runner.parse(text)

    def test_nothing_may_follow_the_last_line(self) -> None:
        with self.assertRaises(runner.Failure):
            runner.parse(passing_run() + "PASS supported-240x400\n")

    def test_notes_without_a_check_are_refused(self) -> None:
        with self.assertRaises(runner.Failure):
            runner.parse("".join(passing_output()) + "  a note\n" + final_line("PASS", 36, 0))


class ExitMarkerTests(unittest.TestCase):
    """The shell wrapper appends one marker after the tool's last line; nothing else may stand where it does."""

    def test_two_markers_are_refused_whatever_their_order(self) -> None:
        for first, second in ((1, 0), (0, 1), (0, 0)):
            with self.subTest(first=first, second=second), self.assertRaises(runner.Failure):
                runner.parse(passing_run(first) + f"{runner.EXIT_MARKER}{second}\n")

    def test_a_marker_before_the_summary_is_refused(self) -> None:
        lines = passing_output()
        text = "".join(lines) + f"{runner.EXIT_MARKER}0\n" + final_line("PASS", len(lines), 0)
        with self.assertRaises(runner.Failure):
            runner.parse(text)

    def test_a_marker_among_the_checks_is_refused(self) -> None:
        lines = passing_output()
        text = "".join(lines[:5]) + f"{runner.EXIT_MARKER}0\n" + "".join(lines[5:]) + final_line("PASS", len(lines), 0)
        with self.assertRaises(runner.Failure):
            runner.parse(text)

    def test_nothing_may_follow_the_marker(self) -> None:
        for extra in ("PASS supported-240x400\n", "  a note\n", "surprise\n"):
            with self.subTest(extra=extra), self.assertRaises(runner.Failure):
                runner.parse(passing_run() + extra)

    def test_a_malformed_marker_is_refused(self) -> None:
        for marker in (f"{runner.EXIT_MARKER}\n", f"{runner.EXIT_MARKER}x\n", f"{runner.EXIT_MARKER}0 0\n",
                       f"{runner.EXIT_MARKER}-1\n"):
            with self.subTest(marker=marker), self.assertRaises(runner.Failure):
                runner.parse("".join(passing_output()) + final_line("PASS", 36, 0) + marker)

    def test_no_marker_is_not_a_proof(self) -> None:
        text = "".join(passing_output()) + final_line("PASS", 36, 0)
        self.assertEqual(runner.evaluate(runner.parse(text)), ["the exit status of the tool was not read"])


class AdbStatusTests(unittest.TestCase):
    """run_tool reads the tool through adb; a failing adb is a failure whatever it printed."""

    class Device:
        serial = "127.0.0.1:1"

        def __init__(self, output: str, returncode: int, stderr: str = "") -> None:
            self.result = subprocess.CompletedProcess([], returncode, output, stderr)

        def run(self, *arguments: str, timeout: int = 30) -> subprocess.CompletedProcess:
            self.arguments = arguments
            return self.result

    def run_tool(self, device: "AdbStatusTests.Device") -> object:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return runner.run_tool(device)

    def test_a_complete_run_with_a_zero_status_is_read(self) -> None:
        device = self.Device(passing_run(), 0)
        report = self.run_tool(device)
        self.assertEqual(runner.evaluate(report), [])
        self.assertEqual(device.arguments[:3], ("-s", "127.0.0.1:1", "shell"))
        self.assertTrue(device.arguments[3].startswith(runner.TOOL))

    def test_a_non_zero_adb_status_is_a_failure_even_for_a_complete_run(self) -> None:
        for status in (1, 255):
            with self.subTest(status=status), self.assertRaises(runner.Failure) as raised:
                self.run_tool(self.Device(passing_run(), status, "error: device offline"))
            self.assertIn(f"adb shell exited {status}", str(raised.exception))
            self.assertIn("device offline", str(raised.exception))

    def test_a_non_zero_adb_status_is_a_failure_with_no_output(self) -> None:
        with self.assertRaises(runner.Failure):
            self.run_tool(self.Device("", 1, "adb: no devices/emulators found"))


if __name__ == "__main__":
    unittest.main()
