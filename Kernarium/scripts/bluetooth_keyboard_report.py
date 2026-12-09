# SPDX-License-Identifier: GPL-2.0-or-later
"""Boot keyboard report layout, also used by the HOGP report characteristics."""

from collections import defaultdict, deque
import re

# Generic Desktop/Keyboard with eight modifiers, a reserved byte and six keys.
# The output report contains the five keyboard LEDs followed by padding.
REPORT_MAP = bytes.fromhex(
    "05 01 09 06 a1 01 "
    "05 07 19 e0 29 e7 15 00 25 01 75 01 95 08 81 02 "
    "75 08 95 01 81 01 "
    "05 08 19 01 29 05 75 01 95 05 91 02 75 03 95 01 91 01 "
    "05 07 19 00 29 df 15 00 26 df 00 75 08 95 06 81 00 c0"
)
ALL_UP = bytes(8)


class NotificationTrace:
    """Correlate one ATT value with the controller's ACL completion event."""

    def __init__(self):
        self.pending = defaultdict(deque)
        self.packet = None
        self.completed_handle = None
        self.completed_event = False
        self.notification = False
        self.expect(None)

    def expect(self, report):
        self.report = report
        self.token = object()
        self.tx = False
        self.completed = False

    def feed(self, line):
        if line.startswith(("<", ">", "=", "@", "*")):
            self.packet = None
            self.notification = False
            self.completed_event = "HCI Event: Number of Completed Packets" in line
            self.completed_handle = None
            match = re.search(r"ACL Data TX: Handle (\d+)\b", line)
            if match:
                self.packet = [None]
                self.pending[int(match[1])].append(self.packet)
        elif self.packet is not None:
            if "ATT: Handle Value Notification (0x1b)" in line:
                self.notification = True
            elif self.notification and (match := re.fullmatch(r"\s*Data:\s*([0-9a-fA-F ]+)\s*", line)):
                value = bytes.fromhex(match[1])
                if value == self.report:
                    self.packet[0] = self.token
                    self.tx = True
        elif self.completed_event:
            if match := re.match(r"\s*Handle:\s*(\d+)\b", line):
                self.completed_handle = int(match[1])
            elif match := re.fullmatch(r"\s*Count:\s*(\d+)\s*", line):
                queue = self.pending.get(self.completed_handle)
                if queue is not None:
                    for _ in range(min(len(queue), int(match[1]))):
                        if queue.popleft()[0] is self.token:
                            self.completed = True
                    if not queue:
                        del self.pending[self.completed_handle]


class KeyboardReport:
    def __init__(self):
        self.modifiers = 0
        self.keys = set()

    def clear(self):
        self.modifiers = 0
        self.keys.clear()
        return ALL_UP

    def update(self, usage, pressed):
        if 0xe0 <= usage <= 0xe7:
            bit = 1 << (usage - 0xe0)
            if pressed:
                self.modifiers |= bit
            else:
                self.modifiers &= ~bit
        elif 0x04 <= usage <= 0xdf:
            if pressed:
                self.keys.add(usage)
            else:
                self.keys.discard(usage)
        else:
            raise ValueError("usage outside the keyboard report map")

        if len(self.keys) > 6:
            slots = b"\x01" * 6  # ErrorRollOver in every key slot
        else:
            slots = bytes(sorted(self.keys)).ljust(6, b"\x00")
        return bytes((self.modifiers, 0)) + slots
