# Deckarium image producer

This producer builds the Deckarium image: a Debian 13 amd64 Steam appliance
with Gamescope, Xwayland and Valve's own native x86-64 Linux Steam client
started with `-gamepadui`, as one read-only EROFS image and the release that
accepts it. It installs no desktop environment and no compatibility tool: the
guest runs the client Valve ships for this architecture, and Steam manages
Proton itself. The image has no i386 multiarch and no 32-bit system loader; the
audit rejects every i386 ELF and every non-x86 ELF.

`system.erofs` is the Debian root with the guest graphics runtime. Of Valve's
files it carries one: the client's installer, the native client binary
`steamrt64/steam` that the pinned client manifest's `steam_steamrt_steamrt64`
package holds alone. The binary bootstraps the whole client, so Steam downloads
its current client from Valve on the first start, onto the data disk, and
updates itself from then on; the image never carries a client that could go
stale. A release has one image and no seed.

The images are built for the accepted 4 KiB x86-64 kernel (a separate artifact,
`kernel/mainline-6.18/slices/x86_64/artifacts/accepted-4k.env`; the release
records its identity as provenance) and the `uml-darwin` emulator.

## Inputs

[`sources.json`](sources.json) is the lock. It pins the two Debian snapshot
timestamps the image's packages come from, Valve's installer (the client
manifest and its version, the installer package, and the binary inside it, each
by name, size and SHA-256), and the digest of the guest graphics source list
(`../vulkan/sources.tsv`). [`packages/`](packages) lists the Debian packages of
the image, its builder and the one backport. The installer is the only
download from Valve; a tracked lock records nothing but the names and digests
of what was fetched.

`resolve-pins.py` proposes a lock from the live services and changes nothing;
`prepare-inputs.py` is the only network stage of a build: it downloads the
pinned installer and graphics inputs, and builds the Debian base and builder
roots from the snapshot with `mmdebstrap`. The build-only Wayland protocols
archive is pinned in [`../vulkan/archives.tsv`](../vulkan/archives.tsv). Fetched
payloads and source clones are checked against their pins before publication.
`prepare-base.sh` records the digests of the root archives as it makes them;
a kept archive is reused only when its sums file names exactly the archives
and their package lists, each once and none a link, in strict checksum syntax
(a bare name is no row), and all still match. Any other root is rebuilt,
never reused or extracted, and only recorded digests are receipted. The roots
are made for one policy digest, which covers the lock, the package lists,
`prepare-base.sh`, `run-in-root.sh` and
`steam_inputs.py`. `prepare-inputs.py --root PATH --verify` (or `--no-fetch`)
re-hashes every prepared payload and reads every prepared source without the
network. Payload names in the receipt are relative to the prepared root, so a
verified cache can be relocated.
Preparation takes an exclusive lock on the resolved input cache and fails
immediately when it is busy. Verification uses the existing cache lock in
shared, read-only mode to avoid reading an in-progress publication.

The lock pins each Debian suite's signed `InRelease` by SHA-256.
`prepare-inputs.py` requires APT to verify the signatures and checks the
indexes APT acquired against those digests before either root installs packages.
The checksum record and its listed Release files must be regular files, and
the APT list directory must contain exactly those Release files.
Successful preparation atomically replaces the cached index checksum record.

## Build

Build on native x86-64 Debian 13 as an ordinary user with passwordless sudo.
Each stage's output path must be absent.

```sh
tools/rootfs/steam-x86_64/prepare-inputs.py --root /work/inputs
tools/rootfs/steam-x86_64/build-graphics.sh --inputs /work/inputs --work /work/graphics \
  --output /work/graphics-out
tools/rootfs/steam-x86_64/build.sh --inputs /work/inputs --graphics /work/graphics-out \
  --installer-notice /work/installer-notice.json --work /work/image --output-dir /work/candidate
```

`build-graphics.sh` builds the guest Venus/Zink runtime inside the builder root
through [`../vulkan/build-runtime.py`](../vulkan/README.md#relocatable-guest-runtime).
The replay commits carry the author and committer Git resolves for the user
running the script, so that user needs a configured identity. `build.sh`
assembles the root, places the installer (`install-installer.py`, which reads
the binary out of the pinned package and writes it through no link) and seals
the image in the compression variants `build.sh --variants` names (`zstd3-1m`,
`zstd15-64k`, `zstd15-16k`; 4 KiB blocks; `zstd15-64k` by default) with the
inventories they share. The splash renderer and the VA-API backend are compiled
in the builder root, so they link exactly the libraries the image ships; the
builder never enters the image.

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

When the image and its kernel are candidates together, pass the kernel
candidate's descriptor with `--kernel-descriptor` to the publisher,
verifier and `--print-acceptance`.

[`image_release.py`](image_release.py) owns the manifest and the verifier;
[`metadata/release-manifest.schema.json`](metadata/release-manifest.schema.json)
describes the manifest, which records a candidate and the digest of every
payload. `build.sh` extracts each sealed image and audits the extraction; the
candidate carries that audit's receipt, which names the image's digest. The
publisher hashes the image once as it stages it and refuses the candidate unless
that digest is the candidate's sum and the receipt's, the receipt names this
commit's audit script and lock, the image's superblock accounts for the whole
file, and the build consumed exactly this commit's input files and built the
guest graphics runtime from the pinned sources. New verification and acceptance
require schema 4. A schema 3 release can be installed against its committed
acceptance descriptor. Accepting is the commit of
[`metadata/accepted-release.env`](metadata/accepted-release.env), whose text
`--print-acceptance` prints: the release ID, the digests of the manifest, the
image and the installer, the data layout, the kernel and the Git object ID of
every path in [`metadata/input-paths.tsv`](metadata/input-paths.tsv). The
manifest's installer fields are the lock's, and its disk policy is the tracked one. `--install` copies the
accepted release below `.build/deckarium/releases`, and
`stage-system-image.py` stages it as `.build/deckarium-system` (the manifest,
the image, `guest/disk-policy.json` and the licence inventory), which an
application bundles as `deckarium-system`.
The licence inventory identifies installed Debian packages and directly
installed components. The Wayland protocols archive and private prefix are
build-only inputs, not shipped components. The graphics receipt carries the
notices measured from the Mesa Venus and Vulkan Loader source trees. Assembly
verifies these against the prepared pinned Git objects. The sealed image audit records the version,
identifier and notice digest for each directly installed component with a
notice in the image. Publication compares those records with the licence
inventory, the pinned graphics provenance and the tracked project notices.
Schema 4 releases reconcile licence rows against the package inventory and
bind these three files through the release manifest.

| File | Contract |
| --- | --- |
| `inventory/packages.tsv` | Tab-separated header and columns `package`, `version`, `architecture`. One row per installed dpkg tuple. |
| `inventory/licences.tsv` | Tab-separated header and columns `package`, `version`, `architecture`, `licences`, `notice_sha256`. The dpkg tuples match the package inventory. Direct components use architecture `-`. |
| `inventory/copyrights.tar.gz` | Gzip-compressed tar with one regular file per distinct notice, named by its lowercase SHA-256. File contents are the exact notice bytes. |

Canonical licence identifiers or expressions appear in `licences`, with
multiple declarations separated by semicolons. For dpkg rows these come from
the short `License` fields in DEP-5 copyright files. A blank dpkg licence name
means catalogue review is pending and the row still names its original notice
digest. In build output the three inventories are in `common/` with the same
basenames. The test-only build option `--pending-installer-notice` leaves both
licence fields empty for `steam-client-installer` and lists that row in
`pending_licences` in `common/candidate-manifest.json`. The schema 4 release
manifest carries the same field. Publication and acceptance require an empty
`pending_licences` list. The normal build uses the
release-approved distribution notice and licence identifier for the pinned
Valve installer member.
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
click). A further rule keeps the runtime's absolute "Kernarium Pointer" from
libinput, so the runtime's relative mouse is the only mouse Gamescope sees.
`enabled-units.txt` lists the units the build enables. `splash/` is the C++20 Kernarium boot and
installation renderer. The audit (`verify-image.py`) requires Gamescope, the
splash renderer, the guest graphics runtime and the VA-API backend with its
session wiring and the installer, and refuses everything else of Valve's: a file
that carries a name only Valve's client has, a second copy of the installer
under any name, and anything beside the installer in its directory. It also
rejects an installed desktop environment.

The audit runs on the tree that is sealed and, in `build.sh`, on the extraction
of the sealed file. It requires the tracked overlay byte for byte, as regular
files of the tracked mode owned by root, and refuses a 32-bit ELF (an x86-64
machine in a 32-bit class included), a setuid or setgid file outside the set
Debian's packages ship, a file writable beyond its owner (the rule is by
group: only a file whose group is `utmp` may be group-writable, whoever owns it,
and none is writable by others), an entry that belongs to anyone but
root, the system account of its package or the uml user's own home (which is
exempt from that rule alone, never from the type, privilege and write checks),
and a special file outside `/dev`. Every program and library (an ELF or
executable file, wherever it is) and every file in a program directory
(`usr/bin`, `usr/sbin`, `usr/games`, `usr/libexec`, `usr/local`, `opt`, `srv`,
and the image's own `usr/share/uml-steam` and `usr/share/uml-vulkan`) must be
named by an installed package's file list, the overlay, the guest graphics
runtime's record or the build's own outputs. Data the system generates (caches,
catalogs, byte code) outside those directories is not accounted for, and
package contents are trusted as the pinned snapshot's packages installed them.

- **Devices.** The system image is `ubd0` and the data disk `ubd1`.
- **Storage.** The EROFS root stays read-only. The data disk is a raw GPT disk
  with one ext4 partition mounted at `/userdata`, whose `home` and `root` are
  bind mounted at `/home` and `/root`; `/run` and `/tmp` are tmpfs. Only the
  user-owned subtrees of `/var` (log, cache, tmp, spool and the state of
  systemd, dbus and polkit) come from the disk; the package database and the
  rest belong to the image and change with it.
- **Installer.** The image holds the installer at
  `/usr/share/uml-steam/installer/steamrt64/steam`. The storage stage copies it
  to `~/.local/share/Steam/steamrt64/steam` when the home has no usable client,
  before the data disk is bound at `/home`. The stage runs as root on a tree the
  user owns, so it walks the disk through directory descriptors that follow no
  link, stages the file exclusively, and sets its owner and mode before the
  rename; the directories it creates belong to the user. A usable client (a
  regular, non-empty file the session user may execute: by its owner bits when
  it owns the file, else its group bits when the file's group is one of its
  groups, else the other bits) is never replaced, since the client
  replaces its own installer by updating; an absent, empty or linked leaf, or
  one that user may not execute, is replaced, and a directory there is
  reported and left alone. The session user's groups are its primary group and
  every group of the image's `/etc/group` that lists it (`getgrouplist`); the
  launcher asks the kernel the same question. A
  full disk or an unexpected entry is logged and leaves no partial file; the
  session then shows that the installer is missing and looks again every 15
  seconds. A home or root home that a full disk could not supply is not
  bound: the image's own empty directories stay and the boot goes on. A
  `/var` subtree is seeded on the disk staged and renamed into place when
  whole, and a completeness record beside it (outside the subtree) is written
  after the rename; one the disk cannot supply is a 32 MiB tmpfs seeded from
  the image for that start, and a layout record a full disk cannot take is
  written at a later start. A subtree that is there without the record (an
  earlier image's, possibly interrupted) is topped up from the image, copying
  only what is missing, each entry staged beside its place and renamed into it,
  and overwriting or removing nothing, and then recorded; if that fails it is
  bound as it is and logged. The layout record and the
  bind sources are opened the same way. Only a lookup that answers "not found"
  means a path is absent: any other answer is retried a few times and then
  stops the boot with a message that the disk could not be read and was not
  changed, so a healthy home or layout is never replaced by an empty or older
  one.
- **First start.** The client finds no installation and downloads and installs
  the current client onto the data disk, which the launcher shows as progress
  on the boot splash. With no network the client refuses to start, in a line
  its log calls fatal; the launcher classifies that line as offline, keeps the
  message on screen and starts the client again every 15 seconds until the
  network is up, as long as offline was the client's last word and no signal
  killed it. Startup is abandoned after 15 minutes without progress, which is a
  growing download count or a new phase in Steam's bootstrap log. SIGTERM and
  SIGHUP stop the client's whole process group and the splash.
- **Data layout.** `metadata/disk-policy.json` carries the data layout version
  (currently 2) and the disk capacities the host creates the data disk with.
  The storage stage records the version in `/userdata/.layout`, refuses a disk
  of a newer version untouched, and takes over a version 1 disk (the prototype,
  which bound all of `/var`) without moving anything.
- **Data-disk safety.** The image-owned init formats only a new partition
  carrying the launcher's initialization marker, repairs existing ext4 with
  `e2fsck -p`, and stops boot with a visible recovery message rather than
  erasing an unrecognized disk. Before systemd starts, the storage stage grows
  ext4 online only on its own exclusive mount, after a successful check and
  layout validation. It leaves a filesystem that already fits its partition
  alone. It logs a failed growth attempt and continues on its mounted disk.
  Recognized filesystems whose geometry exceeds the partition are refused
  before preen can write. Later boots never replace an existing home's files.
- **Session.** `steam-gaming.service` starts a Gamescope session as the
  image-owned `uml` user. The session is ready when the X window
  `Steam Big Picture Mode` becomes viewable.
- **Controllers.** The `/dev/uhid` udev event activates
  `kernarium-gamepad.service` under a dedicated unprivileged account with
  access to that device. It uses the shared
  [Android relay sources](../../../android/lineage-24/overlay/gamepad) and
  their AGP1 protocol on vsock port 5558. Only the host CID can connect.
  Host HID descriptors and reports create the guest controllers, and HID output
  reports return to the host for rumble. The relay carries its Apache-2.0 notice.
- **Shutdown.** `steam-shutdown.service` stops before the session and asks the
  client to exit (`steam -shutdown`, at most 40 seconds) before systemd powers
  the machine off.

The host scans raw guest console bytes for a record separator (hex 1E),
the exact ASCII payload below, and a unit separator (hex 1F). A fresh record
separator starts a new frame even in the middle of console output. Match only
the six payloads with both delimiters and preserve incomplete frames across
reads. These records convey progress. Steam emits each of its stages once per
gaming session, including sessions that retry bootstrap.

| Stage | Frame payload (between 1E and 1F) | When emitted |
| --- | --- | --- |
| Disk growth | `DECKARIUM disk-growth grown` | The checked ext4 filesystem's block count increased. |
| Disk growth | `DECKARIUM disk-growth unchanged` | Ext4 already occupies all whole blocks in the partition. |
| Disk growth | `DECKARIUM disk-growth refused` | The disk could not be checked, mounted or accepted, or the growth attempt failed. |
| Game disk ready | `DECKARIUM stage game-disk-ready` | The storage stage has prepared the data disk and its bind mounts. |
| Steam starting | `DECKARIUM stage steam-starting` | The supervisor starts the first client process. |
| Steam ready | `DECKARIUM stage steam-ready` | The supervisor first sees the Big Picture window viewable. |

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
  --rootfs /path/to/guest/system.erofs \
  --userdata /path/to/your-userdata.img --size-gib 32 \
  -- --video --gpu-display=native
```

The launcher owns the storage, init, console, memory and engine arguments and
rejects them in the trailing pass-through list. It creates a sparse GPT disk
only when `--userdata` is absent and holds an exclusive launch lock; the size
option applies at creation only and never resizes or resets existing data. Keep
the data disk backed up separately from the replaceable image. The first start
on a new disk needs the network and a few GiB of the disk; the disk policy's
minimum and default capacities (`metadata/disk-policy.json`) leave room for games.

## Tests

`tests/tooling/rootfs/test_steam_x86_64_*.py` cover the lock and inputs, the
audit, the storage stage, the release tools and the embedded-artifact check on
synthetic trees (see [`docs/testing.md`](../../../docs/testing.md#rootfs-contract)).
