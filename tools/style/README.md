<!-- SPDX-License-Identifier: GPL-2.0-or-later -->

# Style policy

The style runners use `excludes.tsv` for generated, carried and byte-pinned
inputs and release holds. A path ending in `/` covers that tree. Exact rows
record any independent holds. Tool ignore files use tree patterns as well.

Adding eligible source or files covered solely by an existing tree row needs
no exclusion refresh. After adding an independently excluded generated output
or a digest record pinning source, or renaming or deleting a listed file, run
`python3 tools/style/sync-excludes.py --write`. The
`repository-style-excludes-sync` tooling test checks the manifest and tool
projections. The static root EditorConfig supplies editing hints.

`sync-excludes.py --verify-commit <revision>` checks a commit for changes to
[Android release](../../android/lineage-24/README.md),
[Deckarium image](../rootfs/steam-x86_64/README.md),
[AOT artifact](../../docs/architecture.md#ahead-of-time-code), and other
byte-pinned inputs. `shell-dialects.tsv` gives the dialect of sourced scripts.
The [lint tools prefix](../../dependencies/README.md) owns the tool versions.
