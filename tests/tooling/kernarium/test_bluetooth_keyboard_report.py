#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "Kernarium" / "scripts"))
from bluetooth_keyboard_report import ALL_UP, KeyboardReport, NotificationTrace  # noqa: E402


class KeyboardReportTests(unittest.TestCase):
    def test_modifiers_stay_held_across_key_transitions(self):
        report = KeyboardReport()
        self.assertEqual(report.update(0xe1, True), bytes.fromhex("02 00 00 00 00 00 00 00"))
        self.assertEqual(report.update(0xe6, True), bytes.fromhex("42 00 00 00 00 00 00 00"))
        self.assertEqual(report.update(0x04, True), bytes.fromhex("42 00 04 00 00 00 00 00"))
        self.assertEqual(report.update(0x04, False), bytes.fromhex("42 00 00 00 00 00 00 00"))
        self.assertEqual(report.update(0xe1, False), bytes.fromhex("40 00 00 00 00 00 00 00"))
        self.assertEqual(report.update(0xe6, False), ALL_UP)

    def test_chord_and_all_up(self):
        report = KeyboardReport()
        report.update(0x07, True)
        chord = bytes.fromhex("00 00 04 07 00 00 00 00")
        self.assertEqual(report.update(0x04, True), chord)
        self.assertEqual(report.update(0x07, True), chord)
        self.assertEqual(report.clear(), ALL_UP)
        self.assertEqual(report.update(0x07, False), ALL_UP)

    def test_rollover_then_release(self):
        report = KeyboardReport()
        report.update(0xe0, True)
        for key in range(4, 9):
            report.update(key, True)
        normal = bytes.fromhex("01 00 04 05 06 07 08 09")
        self.assertEqual(report.update(9, True), normal)
        self.assertEqual(report.update(10, True), bytes.fromhex("01 00 01 01 01 01 01 01"))
        self.assertEqual(report.update(10, False), normal)

    def test_invalid_usage_leaves_report_unchanged(self):
        report = KeyboardReport()
        for invalid in (-1, 0, 1, 3, 0xe8, 0x100):
            with self.subTest(usage=invalid), self.assertRaises(ValueError):
                report.update(invalid, True)
        self.assertEqual(report.update(4, False), ALL_UP)


class NotificationTraceTests(unittest.TestCase):
    def test_completion_must_cover_the_matching_acl_packet(self):
        trace = NotificationTrace()
        trace.expect(bytes.fromhex("02 00 00 00 00 00 00 00"))
        for line in (
            "< ACL Data TX: Handle 64 flags 0x00 dlen 7",
            "< ACL Data TX: Handle 64 flags 0x00 dlen 15",
            "      ATT: Handle Value Notification (0x1b) len 10",
            "          Data: 0200000000000000",
            "> HCI Event: Number of Completed Packets (0x13) plen 5",
            "        Handle: 64",
            "        Count: 1",
        ):
            trace.feed(line)
        self.assertTrue(trace.tx)
        self.assertFalse(trace.completed)
        for line in (
            "> HCI Event: Number of Completed Packets (0x13) plen 5",
            "        Handle: 65",
            "        Count: 1",
        ):
            trace.feed(line)
        self.assertFalse(trace.completed)
        for line in (
            "> HCI Event: Number of Completed Packets (0x13) plen 5",
            "        Handle: 64",
            "        Count: 1",
        ):
            trace.feed(line)
        self.assertTrue(trace.completed)


if __name__ == "__main__":
    unittest.main()
