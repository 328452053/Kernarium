#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The committed golden data disks still describe what boot.py writes.

The runtime's data disk is tested against golden files generated from the Steam
launcher's own writer (steam_data_disk_golden.py). This test regenerates them
with sgdisk and requires the layout to be unchanged, apart from the identifiers
sgdisk makes at random. It skips when sgdisk is not installed.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import steam_data_disk_golden as golden  # noqa: E402

COMMITTED = golden.ROOT / "tests/unit/block/data-disk-golden"
SKIP = 77


class GoldenDisks(unittest.TestCase):
    def test_a_committed_file_has_the_shape_the_unit_test_reads(self) -> None:
        for size in golden.SIZES_GIB:
            data = (COMMITTED / golden.golden_name(size)).read_bytes()
            self.assertEqual(len(data), golden.HEAD_SECTORS * golden.SECTOR + golden.SECTOR + 27)
            self.assertEqual(data[:8], b"\0" * 8)
            self.assertEqual(data[510:512], b"\x55\xaa")
            self.assertEqual(data[512:520], b"EFI PART")
            self.assertEqual(data[-27:], b"KERNARIUM NEW USER DATA v1\n")

    def test_boot_py_still_writes_these_disks(self) -> None:
        for size in golden.SIZES_GIB:
            committed = (COMMITTED / golden.golden_name(size)).read_bytes()
            self.assertEqual(
                golden.masked(golden.generate(size)),
                golden.masked(committed),
                f"boot.py's {size} GiB disk changed; regenerate the golden files "
                "and read the unit test's expectations again",
            )

    def test_the_identifiers_are_random_per_disk(self) -> None:
        first, second = golden.generate(4), golden.generate(4)
        self.assertNotEqual(first, second)
        self.assertEqual(golden.masked(first), golden.masked(second))


if __name__ == "__main__":
    if shutil.which("sgdisk") is None:
        print("sgdisk is not installed; skipping", file=sys.stderr)
        raise SystemExit(SKIP)
    unittest.main()
