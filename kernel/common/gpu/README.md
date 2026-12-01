# Private Virtio-GPU memory-report contract

`virtio_gpu_uml.h` owns the packed little-endian wire of one private extension
of the Virtio-GPU device (`VIRTIO_GPU_F_UML_MEMORY_REPORT`): the host reports
device memory budget pressure and per-process holders to the guest kernel. It
is independent of the public API and the host/kernel bridge ABI, and the wire
is the same for every maintained kernel slice.

The device offers the feature only while its renderer has a memory budget. The
query (`VIRTIO_GPU_CMD_UML_GET_MEMORY`) answers immediately from host counters
without waiting for the renderer; `SUBSCRIBE` enables `VIRTIO_GPU_EVENT_UML_MEMORY`
notifications on pressure transitions and refusals; and `GUEST_RECLAIMS` stands
down the host's own reclaimer for the connection. Wire fields and flags are
documented in `virtio_gpu_uml.h`; pressure evaluation and thresholds live in
`darwin/device/gpu/memory_pressure.hpp` and
[`docs/graphics.md`](../../../docs/graphics.md#device-memory-budget); and the
[kernel README](../README.md#devices) owns the guest sysfs file.

Edit the canonical header, then run `sync-protocol.py --kernel-source PATH`
(or `--verify`) to synchronize `drivers/gpu/drm/virtio/virtgpu_uml.h` and check
for upstream `virtio_gpu.h` code collisions; amend the owning topic and
regenerate each line's series. Never edit generated patch output. A change to
the driver runs `guest-virtgpu-memory-report` before a kernel release.
