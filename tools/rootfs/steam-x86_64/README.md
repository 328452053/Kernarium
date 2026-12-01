# Steam x86-64 gaming rootfs

This producer builds a Debian 13 amd64 Steam appliance (Gamescope, Xwayland,
native x86-64 Steam client with `-gamepadui`; no desktop environment, no i386
multiarch or 32-bit system loader; audit rejects i386 ELFs outside Steam's
bundled compatibility paths and all non-x86 ELFs). It runs on the accepted 4 KiB
x86-64 kernel and `uml-darwin`.

The default build retains Debian Mesa (unusable by Gamescope for Vulkan). The
Vulkan build imports a receipt-verified x86-64 Mesa/Venus and Vulkan-Loader
runtime via `../vulkan/install-runtime.py` and selects Zink for Xwayland/OpenGL;
this qualifies neither game rendering nor Vulkan conformance.

## Inputs and build

[`sources.json`](sources.json) and [`steam-client.manifest`](steam-client.manifest)
pin the Debian suite, Steam client manifest/digest, and runtime snapshot (first
boot downloads Valve's delta to current). Build on native x86-64 Debian 13 with
passwordless sudo; `prepare-inputs.py` is the only network stage (`--verify`
checks offline) and does not use `dependencies/prepare.sh`:

```sh
tools/rootfs/steam-x86_64/prepare-inputs.py --root /work/steam-x86-inputs
tools/rootfs/steam-x86_64/build.sh --inputs /work/steam-x86-inputs \
  --work /work/steam-x86-image --output /work/steam-x86_64-gaming.erofs
```

Add `--vulkan-root` and `--vulkan-receipt` for the Vulkan variant. Work and
output paths must be absent; the builder compiles `splash/` and the VA-API
backend ([`tools/video/va-v4l2`](../../video/va-v4l2/README.md#in-the-steam-x86-64-image))
offline inside a builder root that never enters the image.

## Image and startup contract

- **Storage.** The EROFS root stays read-only. A separate raw GPT disk holds one
  ext4 partition at `/userdata` (`home`, `var`, `root` bind-mounted; `/run` and
  `/tmp` on tmpfs).
- **Data-disk safety.** The image-owned init formats only a new partition
  carrying the launcher's initialization marker, repairs existing ext4 with
  `e2fsck -p`, and stops with a recovery message rather than erasing an
  unrecognized disk. Later boots never reseed an existing home.
- **Session.** `steam-gaming.service` runs Gamescope as `uml`; readiness is a
  viewable `Steam Big Picture Mode` X window.

## Interactive boot

```sh
python3 tools/rootfs/steam-x86_64/boot.py \
  --emulator /path/to/uml-darwin \
  --rootfs /path/to/steam-x86_64-gaming.erofs \
  --userdata /path/to/your-userdata.img --size-gib 32 \
  -- --video --gpu-display=native
```

`boot.py` owns storage/init/console/memory/engine arguments, creates a sparse
GPT disk only when `--userdata` is absent (`--size-gib` applies at creation
only and never resizes or resets existing data), and holds an exclusive launch
lock. Keep the data disk backed up separately from the replaceable rootfs.
