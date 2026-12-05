#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the streaming-safety walk still catches what it caught.

test_gadget_streaming_safety.py lets code translated for streaming mode reach
one place beyond the region: the two-word chain-limit tail every block link's
exit shares (uml_arm64_gadget_chain_limit_exit, last in the run part). This
patches copies of a linked image, in memory, and checks that the walk

- passes the image as linked;
- still reports a branch that leaves the region anywhere but that tail, for
  the exit's own branch moved one word past the tail and to the run part's
  first word;
- walks the tail as code, so reports an AdvSIMD word put in it; and
- reports a tail that is not `mov w0, wzr ; b leave`, whether its first word
  or its branch is changed.

usage: test_gadget_streaming_safety_tail.py IMAGE
"""

from __future__ import annotations
# Standalone runners must not leave source-adjacent bytecode caches.
__import__("sys").dont_write_bytecode = True

import argparse
import importlib.util
import struct
import sys
from pathlib import Path

CHECKER = Path(__file__).with_name("test_gadget_streaming_safety.py")
MOVI_V0_4S = 0x4F000400  # an AdvSIMD word


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


checker = load("gadget_streaming_safety", CHECKER)
layout = checker.layout


def branch(source: int, destination: int) -> int:
    return 0x14000000 | ((destination - source) // 4) & 0x03FFFFFF


class Patched(layout.Image):
    """An image whose bytes are the given ones, not a file's."""

    def __init__(self, data: bytes, name: str):
        layout.macho.MachO.__init__(self, data, name)


def patched(path: Path, edits: dict[int, int]) -> Patched:
    """The image at `path` with the word at each address replaced."""
    original = layout.Image(path)
    text = original.sections[("__TEXT", "__text")]
    data = bytearray(path.read_bytes())
    for address, word in edits.items():
        struct.pack_into("<I", data, text.offset + address - text.address,
                         word)
    return Patched(bytes(data), str(path))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", type=Path)
    path = parser.parse_args().image
    rows = checker.streaming_rows(checker.SME_PART)
    image = layout.Image(path)
    text = image.sections[("__TEXT", "__text")]
    tail = image.symbols["uml_arm64_gadget_chain_limit_exit"]
    tail_end = tail + 4 * checker.TAIL_WORDS
    runs = image.symbol("uml_arm64_gadget_region_runs")
    region = (image.symbol("uml_arm64_gadget_region_bank"),
              image.symbol("uml_arm64_gadget_sme_section_end"))
    exits = [address for address in range(*region, 4)
             if (word := image.words(text, address, address + 4)[0])
             & 0xFC000000 == 0x14000000
             and layout.target(word, address) == tail]
    leave_branch = tail + 4
    failures = []

    def case(name: str, edits: dict[int, int], *expected: str) -> None:
        errors = checker.check_image(patched(path, edits), path, rows)
        missing = [text for text in expected
                   if not any(text in error for error in errors)]
        if (not expected and errors) or missing:
            failures.append(name)
            print(f"FAIL {name}: expected {list(expected) or 'no error'}, "
                  f"got {errors[:5]}", file=sys.stderr)
        else:
            print(f"ok   {name}")

    if not exits:
        print(f"{path}: no branch to the chain-limit tail", file=sys.stderr)
        return 1
    case("as linked", {})
    case("exit branches just past the tail",
         {address: branch(address, tail_end) for address in exits},
         "leaves the region")
    case("exit branches to the run part's first word",
         {address: branch(address, runs) for address in exits},
         "leaves the region")
    case("an AdvSIMD word in the tail", {tail: MOVI_V0_4S},
         "chain-limit tail is not", "AdvSIMD word 4f000400 in streaming mode")
    case("the tail branches into the run part",
         {leave_branch: branch(leave_branch, runs)},
         "chain-limit tail is not", "leaves the region")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
