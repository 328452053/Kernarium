#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check that the x86-64 gadget engine's guest sampler exports only the hooks
the executor uses.

darwin/cpu/x86_64/gadgets/guest_sampler.cpp is built twice: into the product
(uml_x86_64_gadgets) and, with UML_X86_GUEST_SAMPLER_TESTING, into the test
variant that carries the test controls and inspection
(uml_x86_64_guest_sampler_test_variant). Test-only hooks stay out of
production targets, so the product object defines exactly the five hooks of
guest_sampler.hpp as external symbols and nothing of the sampler class. When
the variant is given, it must define the entry to its test controls
(make_sampler_under_test), which proves the check sees such symbols. A self-check feeds the product check a
listing with an extra export and one that lacks a hook, and fails if it
accepts either.

usage: test_guest_sampler_exports.py --nm NM --product OBJECT [--variant OBJECT]
"""

from __future__ import annotations
# Standalone runners must not leave source-adjacent bytecode caches.
__import__("sys").dont_write_bytecode = True

import argparse
import subprocess
import sys

HOOKS = {
    "guest_sampling_enter", "guest_sampling_leave", "guest_sampling_register",
    "guest_sampling_translated", "guest_sampling_unregister",
}
NAMESPACE = "uml::cpu::x86_64::gadgets::diagnostics::"
CONTROL = "make_sampler_under_test"
# Strong definitions: text, data, bss and absolute symbols.
STRONG = {"T", "D", "S", "B", "A"}


def exports(listing: str) -> list[str]:
    """The names a demangled `nm -g -U -C` listing defines strongly."""
    names = []
    for line in listing.splitlines():
        # An address (or dashes, for an object that is not yet linked), the
        # kind of symbol, and its name, which may hold spaces.
        fields = line.split(None, 2)
        if len(fields) == 3 and fields[1] in STRONG and \
                set(fields[0]) <= set("0123456789abcdef-"):
            names.append(fields[2])
    return names


def product_problems(listing: str) -> list[str]:
    names = exports(listing)
    problems = []
    found = {name.split("(")[0][len(NAMESPACE):] for name in names
             if name.startswith(NAMESPACE)}
    for extra in sorted(found - HOOKS):
        problems.append(f"the product object exports {extra}")
    for missing in sorted(HOOKS - found):
        problems.append(f"the product object lacks the hook {missing}")
    for name in names:
        if not name.startswith(NAMESPACE) and (
                "ampler" in name or "ampling" in name):
            problems.append(f"the product object exports {name}")
    return problems


def listing_of(nm: str, path: str) -> str:
    result = subprocess.run([nm, "-g", "-U", "-C", path], check=True,
                            capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, timeout=60)
    return result.stdout


def self_check() -> list[str]:
    hooks = "\n".join(f"0000000000000000 T {NAMESPACE}{hook}(int)"
                      for hook in sorted(HOOKS))
    failures = []
    if product_problems(hooks):
        failures.append("the self-check's own listing was refused")
    extra = hooks + f"\n0000000000000000 T {NAMESPACE}{CONTROL}(int)"
    if not product_problems(extra):
        failures.append("an exported test control was accepted")
    fewer = "\n".join(hooks.splitlines()[1:])
    if not product_problems(fewer):
        failures.append("a missing hook was accepted")
    outside = hooks + "\n0000000000000000 T global_sampler()"
    if not product_problems(outside):
        failures.append("an exported sampler function was accepted")
    return failures


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--nm", required=True)
    parser.add_argument("--product", required=True)
    parser.add_argument("--variant")
    arguments = parser.parse_args()
    failures = self_check()
    failures += product_problems(listing_of(arguments.nm, arguments.product))
    if arguments.variant:
        if not any(CONTROL in name for name in
                   exports(listing_of(arguments.nm, arguments.variant))):
            failures.append(f"the test variant does not define {CONTROL}")
    for failure in failures:
        print(failure, file=sys.stderr)
    if failures:
        return 1
    print("x86-64 guest sampler exports tests passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
