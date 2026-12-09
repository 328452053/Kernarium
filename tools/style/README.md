<!-- SPDX-License-Identifier: GPL-2.0-or-later -->

# Style policy

`excludes.tsv` records the tracked paths outside the repository style tools'
scope. Permanent exclusions cover generated or carried files, byte-copied
kernel headers, and paths owned by other tooling. The Android overlay, release
inputs, and byte-pinned sources are excluded while their owning workflows depend
on their bytes. An exclusion records every applicable hold.

After a tracked exclusion changes, run `python3 tools/style/sync-excludes.py --write`
to refresh the manifest and the editor and tool settings. EditorConfig applies
to eligible tracked sources. The `repository-style-excludes-sync` tooling test
checks the generated settings against the tracked tree.

`sync-excludes.py --verify-commit <revision>` checks a commit for changes to
[Android release](../../android/lineage-24/README.md),
[Deckarium image](../rootfs/steam-x86_64/README.md),
[AOT artifact](../../docs/architecture.md#ahead-of-time-code), and other
byte-pinned inputs. Release trees expand to their tracked files. Digest records
identify pinned source paths even when those sources have drifted.

`shell-dialects.tsv` gives the dialect of sourced scripts that have no
shebang. The [lint tools prefix](../../dependencies/README.md) owns the
formatter and linter versions.
