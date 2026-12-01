# Virtio input

`darwin/device/input/virtio` is the host end of the guest's Virtio-input devices
(device ID 18) over the common vhost-user transport. `darwin/device/input/vnc`
turns a VNC client's keys and pointer into events for the touchscreen and the
side-key keyboard.

## Devices

Each device has a permanent identity (`BUS_VIRTUAL`, vendor `1af4`, product,
name and `uniq` serial) and additive-only event bitmaps, because Android keys
keyboard layouts and settings to them (`virtio_input_device.cpp`):

| Kind | Product | Name | Serial |
|---|---|---|---|
| touchscreen | 0001 | Kernarium Touchscreen | `kernarium-touch-0` |
| side keys | 0002 | Kernarium Keyboard | `kernarium-keyboard-0` |
| hardware keyboard | 0003 | Kernarium Hardware Keyboard | `kernarium-hardware-keyboard-0` |
| mouse | 0004 | Kernarium Mouse | `kernarium-mouse-0` |
| pointer | 0005 | Kernarium Pointer | `kernarium-pointer-0` |

- The pointer is the mouse's absolute half (`BTN_TOOL_MOUSE` with absolute
  positions scaled uniformly onto the display); the hardware keyboard maps HID
  usages without key repeat (Android repeats keys and owns the layout);
  `LED_MISC` on the mouse signals Android pointer capture.
- Side keys advertise `SW_CAMERA_LENS_COVER` only when stated before boot
  (`EventQueue::setSwitch`), reporting it first and after every reset as
  Android's hardware camera privacy switch
  ([`darwin/device/camera`](../camera/README.md)).

## Connected state

The hardware keyboard, mouse and pointer exist from boot and are plugged and
unplugged dynamically (`EventQueue::Attachment::pluggable`); the mouse and
pointer are plugged together as one mouse to Android.

- A device advertises its event bitmaps only while plugged and probed, and
  raises configuration changes only for visible transitions.
- Unplugging first sends releases for every held key, button and pointer
  contact; input for an unplugged device is dropped.
- Input arriving while a plugged device awaits the driver's registration notice
  ([`kernel/common/input`](../../../kernel/common/input/README.md)) waits in a
  bounded hold (`EventQueue::heldEventLimit`); overflow drops held input and
  resets host tracking until registration. A kernel without the driver change
  never registers a plugged device.
- Queue overflow drops a report whole and sends one synthetic release for all
  held keys and contacts (`HeldInput`) on the next accepted report or drain.
- Only key/button presses and whole wheel detents wake a suspended guest;
  motion and releases never do.
- `HardwareInput::setStatusCallback` reports lock LEDs, pointer capture, and
  driver registration changes; `RegistrationSummary` maps these to the
  runtime's `KERNARIUM_RUNTIME_INPUT_STATUS_KEYBOARD_REGISTERED` and
  `_POINTER_REGISTERED` notices.

## macOS launcher

`--hardware-input` (requiring `--gpu` with a VNC or native display) exposes the
Andarium input device set, auto-plugging keyboard/mouse on first input and
logging state changes to stderr (`hardware_input_bridge.hpp`).

## Testing

`ctest -R '^virtio-input-'` (unit), `run_launcher_refusals.py` (launcher option
checks), and `guest-hardware-input` (integration).
