# SPDX-License-Identifier: GPL-2.0-or-later
"""BlueZ HID keyboard for the device automation tests. See bluetooth-keyboard.py."""

import os
import re
import select
import signal
import subprocess
import time

import dbus
import dbus.service
from dbus.mainloop.glib import DBusGMainLoop
from gi.repository import GLib

from bluetooth_keyboard_report import ALL_UP, REPORT_MAP, KeyboardReport, NotificationTrace

BLUEZ = "org.bluez"
PROPS = "org.freedesktop.DBus.Properties"
OBJECTS = "org.freedesktop.DBus.ObjectManager"
ADAPTER = BLUEZ + ".Adapter1"
DEVICE = BLUEZ + ".Device1"
GATT = BLUEZ + ".GattManager1"
ADV = BLUEZ + ".LEAdvertisingManager1"
AGENTS = BLUEZ + ".AgentManager1"
AGENT = BLUEZ + ".Agent1"
SERVICE = BLUEZ + ".GattService1"
CHAR = BLUEZ + ".GattCharacteristic1"
DESC = BLUEZ + ".GattDescriptor1"
ADVERTISEMENT = BLUEZ + ".LEAdvertisement1"
APP_PATH = "/org/kernarium/test_keyboard"
ADV_PATH = APP_PATH + "/advertisement"
AGENT_PATH = APP_PATH + "/agent"
NAME = "Lab Keyboard"
APPEARANCE = 0x03c1
ADV_TIMEOUTS = {"proof": 45, "pair": 180, "reconnect": 120}
CALL_TIMEOUT = 4
ROW_TIMEOUT = 900


def uuid(short):
    return f"0000{short:04x}-0000-1000-8000-00805f9b34fb"


HID, BATTERY, DIS = (uuid(short) for short in (0x1812, 0x180f, 0x180a))
READ = ("read", "encrypt-read")
NOTIFY = READ + ("notify",)
WRITE = ("write", "write-without-response", "encrypt-write")
WRITE_COMMAND = ("write-without-response", "encrypt-write")


class Refused(dbus.DBusException):
    _dbus_error_name = BLUEZ + ".Error.Rejected"


class NotPermitted(dbus.DBusException):
    _dbus_error_name = BLUEZ + ".Error.NotPermitted"


class Attribute(dbus.service.Object):
    def __init__(self, bus, path, interface, **properties):
        super().__init__(bus, path)
        self.path = path
        self.interface = interface
        self.properties = dbus.Dictionary(properties, signature="sv")

    @dbus.service.method(PROPS, in_signature="s", out_signature="a{sv}")
    def GetAll(self, interface):
        if interface != self.interface:
            raise NotPermitted()
        return self.properties


class Descriptor(Attribute):
    def __init__(self, bus, char, report_type):
        super().__init__(bus, char.path + "/reference", DESC,
                         UUID=uuid(0x2908), Characteristic=dbus.ObjectPath(char.path),
                         Flags=dbus.Array(READ, signature="s"))
        self.value = dbus.ByteArray(bytes((0, report_type)))

    @dbus.service.method(DESC, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        return self.value[int(options.get("offset", 0)):]


class Characteristic(Attribute):
    def __init__(self, bus, service, index, short, flags, value, size=None):
        super().__init__(bus, f"{service.path}/char{index}", CHAR, UUID=uuid(short),
                         Service=dbus.ObjectPath(service.path),
                         Flags=dbus.Array(flags, signature="s"))
        self.value = value
        self.size = size
        self.notifying = False
        self.on_stop = None
        self.writes = 0

    @dbus.service.method(CHAR, in_signature="a{sv}", out_signature="ay")
    def ReadValue(self, options):
        return dbus.ByteArray(self.value[int(options.get("offset", 0)):])

    @dbus.service.method(CHAR, in_signature="aya{sv}", out_signature="", byte_arrays=True)
    def WriteValue(self, value, options):
        if self.size != len(value) or options.get("offset", 0):
            raise NotPermitted()
        if str(self.properties["UUID"]) in (uuid(0x2a4c), uuid(0x2a4e)) and value[0] not in (0, 1):
            raise NotPermitted()
        self.value = bytes(value)
        self.writes += 1

    @dbus.service.method(CHAR)
    def StartNotify(self):
        if "notify" not in self.properties["Flags"]:
            raise NotPermitted()
        self.notifying = True

    @dbus.service.method(CHAR)
    def StopNotify(self):
        self.notifying = False
        if self.on_stop:
            self.on_stop()

    @dbus.service.signal(PROPS, signature="sa{sv}as")
    def PropertiesChanged(self, interface, changed, invalidated):
        pass

    def publish(self, report):
        self.value = report
        if self.notifying:
            self.PropertiesChanged(CHAR, {"Value": dbus.ByteArray(report)}, [])


class Application(dbus.service.Object):
    def __init__(self, bus, existing_dis):
        super().__init__(bus, APP_PATH)
        self.attributes = []

        def service(name, identifier):
            obj = Attribute(bus, APP_PATH + "/" + name, SERVICE,
                            UUID=identifier, Primary=dbus.Boolean(True))
            self.attributes.append(obj)
            return obj

        def char(parent, short, flags, value=b"", size=None, reference=None):
            obj = Characteristic(bus, parent, len(self.attributes), short, flags, value, size)
            self.attributes.append(obj)
            if reference is not None:
                self.attributes.append(Descriptor(bus, obj, reference))
            return obj

        hid = service("hid", HID)
        char(hid, 0x2a4a, READ, b"\x11\x01\x00\x02")  # HID 1.11, normally connectable
        char(hid, 0x2a4b, READ, REPORT_MAP)
        char(hid, 0x2a4c, WRITE_COMMAND, size=1)  # Suspend / Exit Suspend
        self.protocol = char(hid, 0x2a4e, READ + WRITE_COMMAND, b"\x01", size=1)
        self.boot_input = char(hid, 0x2a22, NOTIFY, ALL_UP)
        self.boot_output = char(hid, 0x2a32, READ + WRITE, b"\x00", size=1)
        self.report_input = char(hid, 0x2a4d, NOTIFY, ALL_UP, reference=1)
        self.report_output = char(hid, 0x2a4d, READ + WRITE, b"\x00", size=1, reference=2)
        char(service("battery", BATTERY), 0x2a19, NOTIFY, b"\x64")
        # Some BlueZ configurations already serve a singular Device Information service.
        if not existing_dis:
            char(service("device_information", DIS), 0x2a50, READ, b"\x01\xff\xff\0\0\0\0")

    @dbus.service.method(OBJECTS, out_signature="a{oa{sa{sv}}}")
    def GetManagedObjects(self):
        return {obj.path: {obj.interface: obj.properties} for obj in self.attributes}

    def input_characteristic(self):
        return self.boot_input if self.protocol.value == b"\x00" else self.report_input

    def publish(self, report):
        active = self.input_characteristic()
        active.publish(report)
        other = self.report_input if active is self.boot_input else self.boot_input
        other.value = report

    def outputs(self):
        return " ".join(f"{mode}_led_writes={char.writes} {mode}_leds=0x{char.value[0]:02x}"
                        for mode, char in (("boot", self.boot_output), ("report", self.report_output)))


class Advertisement(Attribute):
    def __init__(self, bus, mode):
        props = dict(Type="broadcast" if mode == "proof" else "peripheral",
                     ServiceUUIDs=dbus.Array([HID, BATTERY, DIS], signature="s"),
                     LocalName=NAME, Appearance=dbus.UInt16(APPEARANCE),
                     Timeout=dbus.UInt16(ADV_TIMEOUTS[mode]))
        if mode == "pair":
            props["Discoverable"] = dbus.Boolean(True)
        super().__init__(bus, ADV_PATH, ADVERTISEMENT, **props)
        self.released = False

    @dbus.service.method(ADVERTISEMENT)
    def Release(self):
        self.released = True


class PairingAgent(dbus.service.Object):
    def __init__(self, bus, peer):
        super().__init__(bus, AGENT_PATH)
        self.peer = peer

    @dbus.service.method(AGENT)
    def Release(self):
        pass

    @dbus.service.method(AGENT)
    def Cancel(self):
        pass

    @dbus.service.method(AGENT, in_signature="o")
    def RequestAuthorization(self, device):
        self.peer.authorize(device)

    @dbus.service.method(AGENT, in_signature="ou")
    def RequestConfirmation(self, device, passkey):
        self.peer.authorize(device)

    @dbus.service.method(AGENT, in_signature="os")
    def AuthorizeService(self, device, identifier):
        if identifier != HID:
            raise Refused()
        self.peer.authorize(device)


def objects(bus):
    root = bus.get_object(BLUEZ, "/")
    return root.GetManagedObjects(dbus_interface=OBJECTS, timeout=CALL_TIMEOUT)


class Monitor:
    """Keep raw btmon output in a pipe. Report only test notification outcomes."""

    def __init__(self, index):
        self.trace = NotificationTrace()
        self.buffer = b""
        self.opened = False
        self.process = subprocess.Popen(
            ["sudo", "-n", "timeout", "-k", "2", str(ROW_TIMEOUT),
             "stdbuf", "-oL", "btmon", "-i", index],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        os.set_blocking(self.process.stdout.fileno(), False)

    def drain(self):
        for _ in range(16):
            try:
                data = os.read(self.process.stdout.fileno(), 8192)
            except BlockingIOError:
                break
            if not data:
                break
            self.buffer += data
            lines = self.buffer.split(b"\n")
            self.buffer = lines.pop()
            for line in lines:
                if line.startswith(b"= Open Index"):
                    self.opened = True
                self.trace.feed(line.decode("ascii", "replace"))

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=2)
        self.process.stdout.close()


class Peer:
    def __init__(self, stopping):
        self.bus = dbus.SystemBus(private=True)
        self.context = GLib.MainContext.default()
        self.stopping = stopping
        tree = objects(self.bus)
        adapters = [(path, props) for path, props in tree.items() if ADAPTER in props]
        if len(adapters) != 1:
            raise ValueError("expected one BlueZ controller")
        self.path, props = adapters[0]
        self.adapter = self.bus.get_object(BLUEZ, self.path)
        self.props = dbus.Interface(self.adapter, PROPS)
        self.gatt = dbus.Interface(self.adapter, GATT)
        self.adv = dbus.Interface(self.adapter, ADV)
        self.agents = dbus.Interface(self.bus.get_object(BLUEZ, "/org/bluez"), AGENTS)
        self.report = KeyboardReport()
        self.mode = None
        self.target = None
        self.app = None
        self.advertisement = None
        self.agent = None
        self.monitor = None
        self.cleanups = []
        self.pairing_cleanups = []
        self.before = self.snapshot()
        if (not all(interface in props for interface in (GATT, ADV))
                or "peripheral" not in props[ADAPTER].get("Roles", [])):
            raise ValueError("controller lacks BlueZ LE peripheral interfaces")
        if (not self.before["Powered"] or any(self.before[key] for key in
                ("Discoverable", "Discovering", "Pairable", "ActiveInstances", "Connected"))):
            raise ValueError("controller must be powered and idle")

    def devices(self):
        return {path: props[DEVICE] for path, props in objects(self.bus).items()
                if DEVICE in props and props[DEVICE]["Adapter"] == self.path}

    def snapshot(self):
        adapter = self.props.GetAll(ADAPTER, timeout=CALL_TIMEOUT)
        keys = ("Powered", "Discoverable", "Discovering", "Pairable", "PairableTimeout", "Alias")
        snapshot = {key: adapter[key] for key in keys}
        snapshot["UUIDs"] = frozenset(adapter["UUIDs"])
        snapshot["ActiveInstances"] = self.props.Get(ADV, "ActiveInstances", timeout=CALL_TIMEOUT)
        devices = self.devices()
        snapshot["Paired"] = sum(bool(props["Paired"]) for props in devices.values())
        snapshot["Connected"] = sum(bool(props["Connected"]) for props in devices.values())
        return snapshot

    @staticmethod
    def status(state):
        fields = ("Powered", "Discoverable", "Discovering", "Pairable",
                  "ActiveInstances", "Paired", "Connected")
        return " ".join(f"{key}={int(state[key])}" for key in fields)

    def pump(self):
        # Bound each turn even if another bus client is busy.
        for _ in range(16):
            if not self.context.iteration(False):
                break
        if self.monitor:
            self.monitor.drain()

    def register(self, method, path):
        # BlueZ queries our exported objects before replying to registration.
        result = []
        method(path, dbus.Dictionary({}, signature="sv"), timeout=CALL_TIMEOUT,
               reply_handler=lambda: result.append(None), error_handler=result.append)
        deadline = time.monotonic() + CALL_TIMEOUT + 1
        while not result and time.monotonic() < deadline and not self.stopping():
            self.pump()
            time.sleep(0.01)
        if not result:
            raise ValueError("registration did not complete")
        if result[0] is not None:
            raise result[0]

    def set_adapter(self, key, value):
        self.props.Set(ADAPTER, key, value, timeout=CALL_TIMEOUT)

    def start(self, mode, address=None, trace=False):
        if self.mode is not None:
            raise ValueError("keyboard already started")
        self.mode = mode
        peers = self.devices()
        self.old_bonds = {path for path, props in peers.items() if props["Paired"]}
        if trace:
            self.monitor = Monitor(self.path.rsplit("/hci", 1)[1])
            deadline = time.monotonic() + CALL_TIMEOUT
            while not self.monitor.opened and time.monotonic() < deadline:
                self.pump()
                time.sleep(0.02)
            if not self.monitor.opened or self.monitor.process.poll() is not None:
                raise ValueError("HCI monitor did not open")
        if mode == "reconnect":
            self.target = next((path for path in self.old_bonds
                                if str(peers[path]["Address"]).upper() == address.upper()), None)
            if self.target is None:
                raise ValueError("named peer is not bonded")
        if mode == "proof":
            output = subprocess.run(["btmgmt", "info"], capture_output=True, text=True,
                                    check=True, timeout=CALL_TIMEOUT).stdout
            settings = re.findall(r"^\s*current settings:\s*([^\n]+)", output, re.M)
            if len(settings) != 1 or {"connectable", "advertising"} & set(settings[0].split()):
                raise ValueError("controller has global connectability or advertising enabled")

        if self.before["UUIDs"] & {HID, BATTERY}:
            raise ValueError("controller already offers HID or Battery")
        existing_dis = DIS in self.before["UUIDs"]
        self.app = Application(self.bus, existing_dis)
        for characteristic in (self.app.boot_input, self.app.report_input):
            characteristic.on_stop = self.reset_when_unsubscribed
        self.register(self.gatt.RegisterApplication, APP_PATH)
        self.cleanups.append(lambda: self.gatt.UnregisterApplication(APP_PATH, timeout=CALL_TIMEOUT))
        active_uuids = set(self.props.Get(ADAPTER, "UUIDs", timeout=CALL_TIMEOUT))
        if not {HID, BATTERY, DIS} <= active_uuids:
            raise ValueError("BlueZ did not list the keyboard service UUIDs")
        if mode == "pair":
            self.agent = PairingAgent(self.bus, self)
            self.agents.RegisterAgent(AGENT_PATH, "NoInputNoOutput", timeout=CALL_TIMEOUT)
            self.pairing_cleanups.append(lambda: self.agents.UnregisterAgent(AGENT_PATH, timeout=CALL_TIMEOUT))
            self.agents.RequestDefaultAgent(AGENT_PATH, timeout=CALL_TIMEOUT)
            self.pairing_cleanups.append(lambda: self.set_adapter("PairableTimeout",
                                                                  self.before["PairableTimeout"]))
            self.set_adapter("PairableTimeout", dbus.UInt32(ADV_TIMEOUTS[mode]))
            self.pairing_cleanups.append(lambda: self.set_adapter("Pairable", dbus.Boolean(False)))
            self.set_adapter("Pairable", dbus.Boolean(True))
        advertisement = self.advertise(mode)
        return (f"RegisterApplication ok UUIDs=1812,180f,180a "
                f"DIS={'native' if existing_dis else 'application'} {advertisement}")

    def advertise(self, mode):
        self.advertisement = Advertisement(self.bus, mode)
        self.register(self.adv.RegisterAdvertisement, ADV_PATH)
        now = self.snapshot()
        if now["ActiveInstances"] != 1:
            raise ValueError("BlueZ did not report exactly one active instance")
        if mode == "proof" and (now["Connected"] or now["Pairable"] or now["Discoverable"]):
            raise ValueError("controller changed during proof")
        return (f"RegisterAdvertisement ok appearance=0x{APPEARANCE:04x} "
                f"type={self.advertisement.properties['Type']} timeout={ADV_TIMEOUTS[mode]} "
                f"instances={int(now['ActiveInstances'])}")

    def finish_pairing(self):
        while self.pairing_cleanups:
            self.pairing_cleanups[-1]()
            self.pairing_cleanups.pop()

    def reconnect(self):
        if self.mode != "pair" or self.target is None:
            raise ValueError("no newly paired test peer")
        device = self.devices().get(self.target, {})
        if not device.get("Bonded", device.get("Paired", False)) or device.get("Connected"):
            raise ValueError("test peer must be bonded and disconnected")
        self.finish_pairing()
        self.advertisement.remove_from_connection()
        self.mode = "reconnect"
        return self.advertise(self.mode)

    def authorize(self, device):
        if not self.advertisement or self.advertisement.released:
            raise Refused()
        if self.target is None and device.startswith(self.path + "/dev_"):
            if device not in self.old_bonds:
                self.target = device
        if device != self.target:
            raise Refused()

    def ready(self):
        if self.mode not in ("pair", "reconnect"):
            return False
        devices = self.devices()
        connected = [path for path, props in devices.items() if props["Connected"]]
        if len(connected) != 1:
            return False
        path = connected[0]
        if not devices[path].get("Bonded", devices[path]["Paired"]):
            return False
        if self.target is None and self.mode == "pair" and path not in self.old_bonds:
            # Some Just Works pairings finish without an Agent1 authorization callback.
            self.target = path
        return self.target == path and self.app.input_characteristic().notifying

    def reset_when_unsubscribed(self):
        if not (self.app.boot_input.notifying or self.app.report_input.notifying):
            self.app.protocol.value = b"\x01"
            self.app.publish(self.report.clear())

    def stop_advertising(self):
        if self.advertisement and not self.advertisement.released:
            self.adv.UnregisterAdvertisement(ADV_PATH, timeout=CALL_TIMEOUT)
            self.advertisement.released = True

    def disconnect(self, for_reconnect=False):
        self.stop_advertising()
        if self.ready():
            self.app.publish(self.report.clear())
        if self.target is not None and self.devices().get(self.target, {}).get("Connected"):
            obj = self.bus.get_object(BLUEZ, self.target)
            if for_reconnect and self.mode == "pair" and self.target not in self.old_bonds:
                # BlueZ's Disconnect blocks incoming LE connections from an untrusted peer.
                props = dbus.Interface(obj, PROPS)
                original = props.Get(DEVICE, "Trusted", timeout=CALL_TIMEOUT)
                if not original:
                    self.cleanups.append(lambda: self.restore_trust(obj, props, original))
                    props.Set(DEVICE, "Trusted", dbus.Boolean(True), timeout=CALL_TIMEOUT)
            obj.Disconnect(dbus_interface=DEVICE, timeout=CALL_TIMEOUT)
        self.report.clear()

    def restore_trust(self, obj, props, original):
        if obj.object_path in self.devices():
            props.Set(DEVICE, "Trusted", original, timeout=CALL_TIMEOUT)

    def forget(self):
        if self.target is None:
            raise ValueError("no test peer selected")
        self.disconnect()
        if self.target in self.devices():
            self.adapter.RemoveDevice(self.target, dbus_interface=ADAPTER, timeout=CALL_TIMEOUT)
        self.target = None

    def close(self):
        errors = []
        if self.mode is not None:
            operations = [self.disconnect, *reversed(self.pairing_cleanups), *reversed(self.cleanups)]
            for operation in operations:
                try:
                    operation()
                except dbus.DBusException as error:
                    errors.append(error.get_dbus_name())
        self.bus.close()
        if self.monitor:
            self.monitor.close()
        return errors

    def send_report(self, report):
        if not self.monitor:
            self.app.publish(report)
            return "local notification queued"
        self.monitor.drain()
        self.monitor.trace.expect(report)
        self.app.publish(report)
        deadline = time.monotonic() + CALL_TIMEOUT
        while time.monotonic() < deadline and not self.monitor.trace.completed and not self.stopping():
            self.pump()
            time.sleep(0.02)
        return (f"local notification queued hci_tx={int(self.monitor.trace.tx)} "
                f"controller_completed={int(self.monitor.trace.completed)} {self.app.outputs()}")

    def run_command(self, command, deadline):
        match command.split():
            case ["start", mode] if mode in ("proof", "pair"):
                return self.start(mode)
            case ["start", "pair", "trace"]:
                return self.start("pair", trace=True)
            case ["start", "reconnect", address] if re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", address):
                return self.start("reconnect", address)
            case ["reconnect"]:
                return self.reconnect()
            case ["outputs"] if self.app is not None:
                return self.app.outputs()
            case ["wait", seconds] if seconds.isascii() and seconds.isdigit() and 1 <= int(seconds) <= max(ADV_TIMEOUTS.values()):
                end = min(deadline, time.monotonic() + int(seconds))
                while time.monotonic() < end and not self.stopping():
                    self.pump()
                    if self.ready():
                        self.stop_advertising()
                        self.finish_pairing()
                        return "subscribed"
                    time.sleep(0.05)
                raise ValueError("timed out waiting for bonded subscription")
            case [event, usage] if event in ("down", "up"):
                if not self.ready():
                    raise ValueError("no bonded subscriber")
                try:
                    report = self.report.update(int(usage, 0), event == "down")
                except ValueError:
                    raise ValueError("invalid keyboard usage") from None
                return self.send_report(report)
            case ["all-up"]:
                if not self.ready():
                    raise ValueError("no bonded subscriber")
                self.app.publish(self.report.clear())
                return "all keys released"
            case ["disconnect"] if self.mode in ("pair", "reconnect"):
                self.disconnect(for_reconnect=True)
                return "disconnected"
            case ["forget"] if self.mode in ("pair", "reconnect"):
                self.forget()
                return "bond removed"
            case _:
                raise ValueError("invalid command")


def run():
    DBusGMainLoop(set_as_default=True)
    stopping = False

    def stop(_signum, _frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    signal.signal(signal.SIGINT, stop)
    peer = Peer(lambda: stopping)
    print("ok ready " + Peer.status(peer.before), flush=True)
    deadline = time.monotonic() + ROW_TIMEOUT
    pending = b""
    stopped = False
    failed = False
    try:
        while time.monotonic() < deadline and not stopping:
            peer.pump()
            if not select.select([0], [], [], 0.05)[0]:
                continue
            chunk = os.read(0, 4096)
            if not chunk:
                break
            pending += chunk
            while b"\n" in pending and not stopping:
                line, pending = pending.split(b"\n", 1)
                if line == b"stop":
                    stopped = True
                    break
                if len(line) > 128 or not line.isascii():
                    raise ValueError("invalid protocol line")
                print("ok " + peer.run_command(line.decode("ascii"), deadline), flush=True)
            if stopped:
                break
            if len(pending) > 128:
                raise ValueError("invalid protocol line")
    except (ValueError, dbus.DBusException, subprocess.SubprocessError) as error:
        diagnostic = error.get_dbus_name() if isinstance(error, dbus.DBusException) else str(error)
        print("error " + diagnostic, flush=True)
        failed = True
    finally:
        errors = peer.close()
        if errors:
            print("error cleanup " + ",".join(errors), flush=True)
            failed = True
        if stopped or peer.mode == "proof":
            # Query on a fresh connection after the exporting bus has closed.
            bus = dbus.SystemBus(private=True)
            peer.bus = bus
            peer.props = dbus.Interface(bus.get_object(BLUEZ, peer.path), PROPS)
            try:
                after = peer.snapshot()
                restored = all(after[key] == peer.before[key] for key in peer.before
                               if key != "Paired" or peer.mode == "proof")
                print(("ok " if restored else "error ") + "stopped " + Peer.status(after)
                      + f" alias_match={int(after['Alias'] == peer.before['Alias'])}"
                      + f" uuids_match={int(after['UUIDs'] == peer.before['UUIDs'])}", flush=True)
                failed = failed or not restored
            finally:
                bus.close()
    return int(failed or not stopped)


if __name__ == "__main__":
    try:
        raise SystemExit(run())
    except (ValueError, dbus.DBusException) as error:
        diagnostic = error.get_dbus_name() if isinstance(error, dbus.DBusException) else str(error)
        print("error " + diagnostic, flush=True)
        raise SystemExit(1) from None
