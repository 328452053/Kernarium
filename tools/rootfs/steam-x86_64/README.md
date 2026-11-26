# Deckarium image producer

This producer builds the Deckarium image: a Debian 13 amd64 Steam appliance
with Gamescope, Xwayland and Valve's own native x86-64 Linux Steam client
started with `-gamepadui`, as two read-only EROFS images and the release that
accepts them. It installs no desktop environment and no compatibility tool:
the guest runs the client Valve ships for this architecture, and Steam manages
Proton itself. The image has no i386 multiarch and no 32-bit system loader; the
audit rejects any i386 ELF outside Steam's own bundled compatibility paths and
every non-x86 ELF.

- `system.erofs` is the Debian root with the guest graphics runtime. It holds
  no file of Valve's.
- `seed.erofs` is Valve's client as its updater would have left it, and
  nothing else: the files of every package the pinned `steam_client_steamrt64`
  manifest names, with that manifest and the updater's list of installed files
  beside them, so the client finds its installation complete and downloads
  nothing until Valve publishes a newer client. The assembly writes below the
  seed's root only: a package or runtime member that would pass through a link
  out of it fails the build. Every release carries both; there is no form
  without a seed.

The images are built for the accepted 4 KiB x86-64 kernel (a separate artifact,
`kernel/mainline-6.18/slices/x86_64/artifacts/accepted-4k.env`; the release
records its identity as provenance) and the `uml-darwin` emulator.

## Inputs

[`sources.json`](sources.json) is the lock. It pins the two Debian snapshot
timestamps the image's packages come from, Valve's client manifest and runtime
by SHA-256, and the digest of the guest graphics source list
(`../vulkan/sources.tsv`). [`steam-client.manifest`](steam-client.manifest) is
the unmodified client manifest the lock names, and
[`packages/`](packages) lists the Debian packages of the image, its builder and
the one backport.

`resolve-pins.py` proposes a lock from the live services and changes nothing;
`prepare-inputs.py` is the only network stage of a build: it downloads what the
lock names, verifies it, and builds the Debian base and builder roots from the
snapshot with `mmdebstrap`. `prepare-inputs.py --root PATH --verify` re-hashes
every prepared payload without the network.

## Build

Build on native x86-64 Debian 13 as an ordinary user with passwordless sudo.
Each stage's output path must be absent.

```sh
tools/rootfs/steam-x86_64/prepare-inputs.py --root /work/inputs
tools/rootfs/steam-x86_64/build-graphics.sh --inputs /work/inputs --work /work/graphics \
  --output /work/graphics-out
tools/rootfs/steam-x86_64/build.sh --inputs /work/inputs --graphics /work/graphics-out \
  --work /work/image --output-dir /work/candidate
```

`build-graphics.sh` builds the guest Venus/Zink runtime inside the builder root
from the pinned sources, through `../vulkan/build-runtime.py`. `build.sh`
assembles the root and the seed and seals each in three compression variants
(`zstd3-1m`, `zstd15-64k`, `zstd15-16k`, 4 KiB blocks) with the inventories they
share. The splash renderer and the VA-API backend are compiled in the builder
root, so they link exactly the libraries the image ships; the builder never
enters the image. `--home-mode copy` builds the prototype's form, which copies
the seed into the data disk at the first start instead of overlaying it.

## Release

A candidate becomes a release in steps, none of which accepts it:

```sh
tools/rootfs/steam-x86_64/publish-release.py --candidate /work/candidate \
  --variant zstd15-64k --release-id ID
tools/rootfs/steam-x86_64/verify-release.py --release PUBLISHED_DIRECTORY
tools/rootfs/steam-x86_64/accept-release.py --source PUBLISHED_DIRECTORY --print-acceptance
tools/rootfs/steam-x86_64/accept-release.py --source PUBLISHED_DIRECTORY --install
tools/rootfs/steam-x86_64/stage-system-image.py
```

[`image_release.py`](image_release.py) owns the manifest and the verifier;
[`metadata/release-manifest.schema.json`](metadata/release-manifest.schema.json)
describes the manifest. The publisher refuses a candidate that was not built
from this commit's lock and input files. Accepting is the commit of
[`metadata/accepted-release.env`](metadata/accepted-release.env), whose text
`--print-acceptance` prints: the release ID, the digests of both images, the
data layout, the kernel and the Git object ID of every path in
[`metadata/input-paths.tsv`](metadata/input-paths.tsv). `--install` copies the
accepted release below `.build/deckarium/releases`, and
`stage-system-image.py` stages it as `.build/deckarium-system` (the manifest,
both images, `guest/disk-policy.json` and the licence inventory), which an
application bundles as `deckarium-system`.
`scripts/check-embedded-artifacts.py --deckarium-image` compares the installed,
staged and packaged copies with the descriptor and the work tree. A change to an
input that the accepted release does not carry is pending until a release
carries it (`AGENTS.md`, "Release builds").

## Image and startup contract

`overlay/` holds what the producer adds to the Debian root: the image-owned
init and its storage preparation, the Gamescope session and its supervisor, the
`steam` launcher, the shutdown unit, the splash hand-off, and the udev rules for
the V4L2 decoder, Steam's controllers and the host's pointer (a touchscreen to
Gamescope, which only then moves its cursor; the launcher moves the cursor out
of Gamescope's parking pixel so the keyboard reaches Big Picture before any
click). `enabled-units.txt` lists the units
the build enables; the gamepad relay's unit joins it with its file under
`overlay/etc/systemd/system/`. `splash/` is the C++20 Kernarium boot and
installation renderer. The audit (`verify-image.py`) requires the native
x86-64 Steam client in the seed, Gamescope, the splash renderer, the guest
graphics runtime and the VA-API backend with its session wiring, refuses any
file of Valve's in the system image, and rejects an installed desktop
environment.

- **Devices.** The system image is `ubd0`, the data disk `ubd1` and the seed
  `ubd2`.
- **Storage.** The EROFS root stays read-only. The data disk is a raw GPT disk
  with one ext4 partition mounted at `/userdata`, whose `home` and `root` are
  bind mounted at `/home` and `/root`; `/run` and `/tmp` are tmpfs. Only the
  user-owned subtrees of `/var` (log, cache, tmp, spool and the state of
  systemd, dbus and polkit) come from the disk; the package database and the
  rest belong to the image and change with it.
- **Seed.** The seed is mounted read-only at `/usr/share/uml-steam/seed`.
  `~/.local/share/Steam` is an overlay of the data disk (`/userdata/steam`) on
  the seed, so a client file that nothing changes stays in the seed and the
  client downloads nothing; the first start copies up, once, the runtime files
  that pressure-vessel hard-links. `copy` home mode copies the seed instead.
  The audit checks each file of the installed-files list against the seed
  tree.
- **Data layout.** `metadata/disk-policy.json` carries the data layout version
  (currently 2) and the disk capacities the host creates the data disk with.
  The storage stage records the version in `/userdata/.layout`, refuses a disk
  of a newer version untouched, and takes over a version 1 disk (the prototype,
  which bound all of `/var`) without moving anything.
- **Data-disk safety.** The image-owned init formats only a new partition
  carrying the launcher's initialization marker, repairs existing ext4 with
  `e2fsck -p`, and stops boot with a visible recovery message rather than
  erasing an unrecognized disk. Later boots never reseed an existing home.
- **Session.** `steam-gaming.service` starts a Gamescope session as the
  image-owned `uml` user. The session is ready when the X window
  `Steam Big Picture Mode` becomes viewable.
- **Shutdown.** `steam-shutdown.service` stops before the session and asks the
  client to exit (`steam -shutdown`, at most 40 seconds) before systemd powers
  the machine off.

## Video decode

Valve's x86-64 CEF has no stateful V4L2 decoder, so its only hardware path is
VA-API, and neither Debian nor upstream has a VA driver for this device. The
image builds and installs its own,
[`tools/video/va-v4l2`](../../video/va-v4l2/README.md#in-the-steam-x86-64-image),
which also records how the session selects it.

## Interactive boot

```sh
python3 tools/rootfs/steam-x86_64/boot.py \
  --emulator /path/to/uml-darwin \
  --rootfs /path/to/guest/system.erofs --seed /path/to/guest/seed.erofs \
  --userdata /path/to/your-userdata.img --size-gib 32 \
  -- --video --gpu-display=native
```

The launcher owns the storage, init, console, memory and engine arguments and
rejects them in the trailing pass-through list. It creates a sparse GPT disk
only when `--userdata` is absent and holds an exclusive launch lock; the size
option applies at creation only and never resizes or resets existing data. Keep
the data disk backed up separately from the replaceable images.

To time a variant to Big Picture, pass its seed to
`tests/perf/run_steam_boot_bench.py` as `--image-extra NAME=ubd2rc=/path/to/seed.erofs`.

## Tests

`tests/tooling/rootfs/test_steam_x86_64_*.py` cover the lock and inputs, the
audit, the storage stage, the release tools and the embedded-artifact check on
synthetic trees (see [`docs/testing.md`](../../../docs/testing.md#rootfs-contract)).
