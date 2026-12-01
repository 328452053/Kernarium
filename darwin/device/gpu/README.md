# Virtio GPU device

`VirtioGpuDevice` is the host end of the guest's Virtio-GPU device: the 2D
path, the Virgl renderer and the Venus render server, behind the common
vhost-user transport (`gpu_vhost_user_server.cpp`). [`docs/graphics.md`](../../../docs/graphics.md)
owns the rendering path and its limits; this file owns what the device does
for the request gate.

## While the request gate is held

The runtime closes the gate (`darwin/device/vhost_user/request_gate.hpp`) while
a guest keeps running with its screen off, and iOS lets no GPU work run. While
it is closed the device calls nothing of the renderer or the display:

- **Answered immediately:** display, EDID and memory queries, cached capability
  sets, and cursor commands.
- **Spooled for replay on open:** host-only Virgl state, draw, context,
  resource and backing commands, answered as success (with any fence completed
  immediately unless a fenced request waits ahead, because guest fences retire
  in order).
- **Parked in order until open:** requests needing the host GPU, host data,
  guest-page access at execution, Venus commands, scanout changes, or anything
  exceeding the spool limits (`held_spool_limits.hpp`). Requests behind a
  parked one are still answered when allowed; stopping a ring while closed ends
  only its parked chains without resetting the device.
- **In-flight fences and timers:** fences owed when the gate closes are
  answered immediately without the renderer so none remain owed while closed;
  an in-flight job may then return wrong readback or compute data or lose a
  cached layer until redrawn, while host memory stays safe. The device's own
  timers wait for the gate (or for discard on guest shutdown).
- **Waiters:** while closed, `RequestGate::waiters` (read via `read_gpu_waiters`)
  names guest processes blocked on parked requests so the application can
  freeze them until the gate opens.

## Build and test

`ctest -R gpu-device-held` in the `macos-unit-gpu` tree holds the contract above.
