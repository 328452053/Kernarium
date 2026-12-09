#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later

from copy import deepcopy
import importlib.util
import json
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

SCRIPTS = Path(__file__).resolve().parents[3] / "Kernarium" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from bluetooth_keyboard_guard import Journal, Row, Transport, operate, serve  # noqa: E402
from bluetooth_keyboard_report import ALL_UP, KeyboardReport  # noqa: E402
from bluetooth_keyboard_trace import Link, NotificationTrace  # noqa: E402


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


ADDRESS = ("02:00:00:00:00:01", "public")
OTHER = ("02:00:00:00:00:02", "public")
OLD = "/adapter/dev_old"
NEW = "/adapter/dev_new"
UNRELATED = "/adapter/dev_unrelated"
ATTRIBUTE = 0x234
LEFT_SHIFT = b"\x02" + bytes(7)


def event(trace, code, body, stamp=0):
    trace.feed(3, bytes((code, len(body))) + body, stamp)


def connect(trace, handle, address=ADDRESS):
    body = b"\x01\x00" + struct.pack("<HBB", handle, 1, 0)
    event(trace, 0x3e, body + bytes.fromhex(address[0].replace(":", ""))[::-1] + bytes(7))


def acl(trace, handle, value, *, cid=4, tx=True, start=True, stamp=100, size=None):
    payload = struct.pack("<HH", len(value) if size is None else size, cid) + value if start else value
    header = handle | ((0 if start else 1) << 12)
    trace.feed(4 if tx else 5, struct.pack("<HH", header, len(payload)) + payload, stamp)


def complete(trace, handle, count=1):
    event(trace, 0x13, struct.pack("<BHH", 1, handle, count))


def notification(attribute=ATTRIBUTE, value=LEFT_SHIFT):
    return struct.pack("<BH", 0x1b, attribute) + value


class NotificationTraceTests(unittest.TestCase):
    def test_completion_must_cover_the_matching_acl_packet(self):
        trace = NotificationTrace()
        connect(trace, 64)
        acl(trace, 64, b"\x0b")
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 99)
        acl(trace, 64, notification())
        complete(trace, 64)
        complete(trace, 65)
        self.assertEqual(trace.result(), (True, False))
        complete(trace, 64)
        self.assertEqual(trace.finish(), (True, True))

    def test_expectation_never_owns_a_packet_started_before_arm(self):
        trace = NotificationTrace()
        connect(trace, 64)
        data = notification()
        acl(trace, 64, data[:3], size=len(data))
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 101)
        acl(trace, 64, data[3:], start=False, stamp=102)
        complete(trace, 64, 2)
        self.assertEqual(trace.finish(), (False, False))

    def test_delayed_drain_uses_kernel_packet_timestamp(self):
        trace = NotificationTrace()
        connect(trace, 64)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 101)
        acl(trace, 64, notification(), stamp=100)
        complete(trace, 64)
        self.assertEqual(trace.finish(), (False, False))

    def test_matches_intended_connection_and_value_handle(self):
        trace = NotificationTrace()
        connect(trace, 64)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 99)
        acl(trace, 65, notification())
        acl(trace, 64, notification(ATTRIBUTE + 1))
        complete(trace, 64)
        self.assertEqual(trace.result(), (False, False))
        acl(trace, 64, notification())
        complete(trace, 64)
        self.assertEqual(trace.finish(), (True, True))

    def test_ambiguous_and_timed_out_values_do_not_match_again(self):
        trace = NotificationTrace()
        connect(trace, 64)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 99)
        acl(trace, 64, notification())
        acl(trace, 64, notification())
        complete(trace, 64, 2)
        self.assertEqual(trace.finish(), (False, False))
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 100)
        acl(trace, 64, notification())
        complete(trace, 64)
        self.assertEqual(trace.finish(), (False, False))

    def test_traced_reconnect_uses_new_generation_and_negotiated_eatt(self):
        trace = NotificationTrace()
        connect(trace, 64)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 100)
        acl(trace, 64, notification())
        event(trace, 5, struct.pack("<BHB", 0, 64, 0x13))
        self.assertEqual(trace.finish(), (True, False))
        connect(trace, 64)
        request = struct.pack("<BBHHHHHH", 0x17, 1, 10, 0x27, 64, 64, 1, 0x40)
        response = struct.pack("<BBHHHHHH", 0x18, 1, 10, 64, 64, 1, 0, 0x41)
        acl(trace, 64, request, cid=5, tx=False)
        acl(trace, 64, response, cid=5)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 100)
        data = notification()
        framed = struct.pack("<H", len(data)) + data
        acl(trace, 64, framed, cid=0x42)
        complete(trace, 64, 2)
        self.assertEqual(trace.result(), (False, False))
        acl(trace, 64, framed, cid=0x40)
        complete(trace, 64)
        self.assertEqual(trace.finish(), (True, True))

    def test_eatt_continuation_cannot_claim_an_earlier_sdu(self):
        trace = NotificationTrace()
        connect(trace, 64)
        request = struct.pack("<BBHHHHHH", 0x17, 1, 10, 0x27, 64, 64, 1, 0x40)
        response = struct.pack("<BBHHHHHH", 0x18, 1, 10, 64, 64, 1, 0, 0x41)
        acl(trace, 64, request, cid=5, tx=False)
        acl(trace, 64, response, cid=5)
        data = notification()
        acl(trace, 64, struct.pack("<H", len(data)) + data[:3], cid=0x40, stamp=100)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 101)
        acl(trace, 64, data[3:], cid=0x40, stamp=102)
        complete(trace, 64, 3)
        self.assertEqual(trace.result(), (False, False))
        acl(trace, 64, struct.pack("<H", len(data)) + data[:3], cid=0x40, stamp=103)
        acl(trace, 64, data[3:], cid=0x40, stamp=104)
        complete(trace, 64)
        self.assertEqual(trace.result(), (True, False))
        complete(trace, 64)
        self.assertEqual(trace.finish(), (True, True))

    def test_completion_of_every_fragment_is_required(self):
        trace = NotificationTrace()
        connect(trace, 64)
        trace.arm(ADDRESS, ATTRIBUTE, LEFT_SHIFT, 100)
        data = notification()
        acl(trace, 64, data[:4], size=len(data))
        complete(trace, 64)
        acl(trace, 64, data[4:], start=False)
        self.assertEqual(trace.result(), (True, False))
        complete(trace, 64)
        self.assertEqual(trace.finish(), (True, True))


def device(identity, *, paired=False, connected=False, trusted=False):
    return dict(zip(("Address", "AddressType"), identity),
                Paired=paired, Connected=connected, Trusted=trusted)


class Daemon:
    def __init__(self):
        self.adapter = dict(Address="02:00:00:00:00:00", Powered=True, Pairable=False,
                            Discoverable=False, Discovering=False, ActiveInstances=0,
                            PairableTimeout=22, Alias="fixture", UUIDs=[])
        self.devices = {OLD: device(OTHER, paired=True, trusted=True)}
        self.changes = []

    def snapshot(self):
        return deepcopy((self.adapter, self.devices))

    def set_adapter(self, key, value):
        self.adapter[key] = value
        self.changes.append((key, value))

    def set_trust(self, path, value):
        self.devices[path]["Trusted"] = value
        self.changes.append(("Trusted", path, value))

    def disconnect(self, path):
        self.devices[path]["Connected"] = False

    def remove(self, path):
        del self.devices[path]
        self.changes.append(("RemoveDevice", path))


class CleanupTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.journal = Journal(Path(scratch) / "state")
        self.addCleanup(os.close, self.journal.lock)
        self.daemon = Daemon()
        self.baseline = self.daemon.snapshot()
        self.row = Row(self.daemon, self.journal)
        self.row.begin([1, 2])
        self.row.open_pairing(100)

    def pair(self, identity=ADDRESS, path=NEW):
        self.row.observe(Link(True, 100, {identity}))
        self.daemon.devices[path] = device(identity, paired=True, connected=True)

    def test_forget_uses_only_a_witnessed_new_bond(self):
        self.assertFalse(self.row.forget(self.daemon.devices))
        with self.assertRaises(ValueError):
            operate(self.row, None, json.dumps(["forget", OLD]))
        self.pair()
        self.daemon.devices[UNRELATED] = device(("02:00:00:00:00:03", "random"), paired=True)
        self.assertTrue(self.row.forget(self.daemon.devices))
        self.assertEqual(self.daemon.changes[-1], ("RemoveDevice", NEW))
        self.assertIn(OLD, self.daemon.devices)
        self.assertIn(UNRELATED, self.daemon.devices)

    def test_preexisting_identity_cannot_be_owned_even_if_path_changes(self):
        del self.daemon.devices[OLD]
        self.pair(identity=OTHER)
        self.assertFalse(self.row.forget(self.daemon.devices))
        self.assertIn(NEW, self.daemon.devices)

    def test_recovers_bond_created_before_ready_and_pairable_state(self):
        self.pair()
        self.assertIsNone(self.row.state["owned"])
        recovery = Row(self.daemon, self.journal)
        with self.assertRaisesRegex(ValueError, "still needs recovery"):
            recovery.begin([3, 4])
        recovery.restore()
        self.assertEqual(self.daemon.snapshot(), self.baseline)
        self.assertIsNone(self.journal.read())
        recovery.begin([3, 4])
        self.assertNotIn(NEW, self.journal.read()["bonds"])

    def test_cleanup_disconnects_a_witnessed_incomplete_pairing(self):
        self.row.observe(Link(True, 100, {ADDRESS}))
        self.daemon.devices[NEW] = device(ADDRESS, connected=True)
        self.row.restore()
        self.assertFalse(self.daemon.devices[NEW]["Connected"])
        self.assertIn(OLD, self.daemon.devices)
        self.assertFalse(any(change[0] == "RemoveDevice" for change in self.daemon.changes))

    def test_recovery_restores_trusted_then_removes_the_row_bond(self):
        self.pair()
        self.row.disconnect(reconnect=True)
        self.assertTrue(self.daemon.devices[NEW]["Trusted"])
        self.assertEqual(self.journal.path.stat().st_mode & 0o777, 0o600)
        recovery = Row(self.daemon, self.journal)
        recovery.restore()
        self.assertEqual(self.daemon.snapshot(), self.baseline)
        self.assertEqual(self.daemon.changes[-2:], [("Trusted", NEW, False), ("RemoveDevice", NEW)])

    def test_restore_retries_bluez_busy_after_exporter_death(self):
        class Busy(Exception):
            def get_dbus_name(self):
                return "org.bluez.Error.Busy"

        original = self.daemon.set_adapter

        def busy_once(key, value):
            if self.daemon.set_adapter.call_count == 1:
                raise Busy()
            original(key, value)

        self.daemon.set_adapter = mock.Mock(side_effect=busy_once)
        self.row.restore()
        self.assertEqual(self.daemon.snapshot(), self.baseline)
        self.assertEqual(self.daemon.set_adapter.call_count, 3)

    def test_guard_restores_after_transport_closes(self):
        self.pair()
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        os.close(write_fd)
        exporter, monitor = mock.Mock(), mock.Mock()
        serve(self.row, monitor, exporter, Transport(read_fd), self.fail, time.monotonic() + 1)
        exporter.kill.assert_called_once_with()
        self.assertEqual(self.daemon.snapshot(), self.baseline)

    def test_deadline_restores_even_with_open_transport(self):
        exporter, monitor, transport = mock.Mock(), mock.Mock(), mock.Mock()
        serve(self.row, monitor, exporter, transport, self.fail, time.monotonic() - 1)
        exporter.kill.assert_called_once_with()
        self.assertEqual(self.daemon.snapshot(), self.baseline)


def load_peer():
    dbus = types.ModuleType("dbus")
    dbus.DBusException = Exception
    dbus.service = types.SimpleNamespace(Object=object, method=lambda *_args, **_kwargs: lambda fn: fn)
    dbus.service.signal = dbus.service.method
    modules = {
        "dbus": dbus,
        "dbus.service": dbus.service,
        "dbus.mainloop.glib": types.SimpleNamespace(DBusGMainLoop=None),
        "gi.repository": types.SimpleNamespace(GLib=None),
    }
    spec = importlib.util.spec_from_file_location("test_keyboard_peer", SCRIPTS / "bluetooth_keyboard_peer.py")
    peer = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, modules):
        spec.loader.exec_module(peer)
    return peer


class PeerTests(unittest.TestCase):
    def setUp(self):
        self.module = load_peer()
        self.peer = self.module.Peer.__new__(self.module.Peer)
        self.peer.report = KeyboardReport()

    def test_rejected_arguments_do_not_echo_operands(self):
        operand = "synthetic-private-operand"
        result = subprocess.run([sys.executable, str(SCRIPTS / "bluetooth-keyboard.py"),
                                 "reconnect", operand], capture_output=True, text=True, timeout=5)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, "keyboard: invalid arguments (see --help)\n")
        with self.assertRaisesRegex(ValueError, "^invalid command$"):
            self.peer.run_command("start reconnect 02:00:00:00:00:01", time.monotonic())

    def test_wait_observes_transport_eof_without_waiting_for_deadline(self):
        read_fd, write_fd = os.pipe()
        self.addCleanup(os.close, read_fd)
        transport = Transport(read_fd)
        self.peer.stopping = transport.poll
        self.peer.pump = mock.Mock(side_effect=[None, None])
        self.peer.ready = mock.Mock(side_effect=lambda: os.close(write_fd) or False)
        with mock.patch.object(self.module.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "waiting for bonded subscription"):
                self.peer.run_command("wait 180", time.monotonic() + 2)
        self.peer.ready.assert_called_once_with()
        self.assertTrue(transport.eof)

    def test_all_up_uses_same_evidence_path_on_link_drop(self):
        self.peer.ready = lambda: True
        self.peer.trace = True
        self.peer.stopping = lambda: True
        self.peer.app = mock.Mock()
        self.peer.app.input_characteristic.return_value.properties = {"Handle": ATTRIBUTE}
        self.peer.app.outputs.return_value = "report_led_writes=0"
        self.peer.guard = mock.Mock()
        self.peer.guard.call.side_effect = [None, (False, False)]
        reply = self.peer.run_command("all-up", time.monotonic() + 1)
        self.assertIn("local notification queued hci_tx=0 controller_completed=0", reply)
        self.peer.app.publish.assert_called_once_with(ALL_UP)
        self.peer.guard.call.assert_has_calls([mock.call("arm", ATTRIBUTE, ALL_UP.hex()),
                                               mock.call("finish")])

    def test_reconnect_tracing_selects_only_the_owned_saved_bond(self):
        self.peer.mode = "pair"
        self.peer.trace = False
        self.peer.devices = lambda: {OLD: device(OTHER, paired=True),
                                     NEW: device(ADDRESS, paired=True)}
        self.peer.guard = mock.Mock()
        self.peer.guard.call.side_effect = [False, True]
        self.peer.finish_pairing = mock.Mock()
        self.peer.advertise = mock.Mock(return_value="advertised")
        self.assertEqual(self.peer.run_command("reconnect trace", time.monotonic()), "advertised")
        self.peer.guard.call.assert_has_calls([mock.call("owned", OLD), mock.call("owned", NEW)])
        self.assertEqual(self.peer.mode, "reconnect")
        self.assertTrue(self.peer.trace)


if __name__ == "__main__":
    unittest.main()
