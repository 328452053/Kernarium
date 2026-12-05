#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check a completed arm64 JIT measurement run for v2 execution and referrals."""

import argparse
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("log", type=Path)
    parser.add_argument("--mode", type=int, choices=range(4), action="append",
                        required=True, help="required SVCR mode (repeatable)")
    parser.add_argument("--path", choices=("entries", "steps", "traps"),
                        default="entries", help="required v2 execution path")
    args = parser.parse_args()
    with args.log.open(encoding="utf-8", errors="replace") as stream:
        finals = [line.split()[2:] for line in stream
                  if line.startswith("JITMEAS final ")]
    if len(finals) != 1:
        print(f"FAIL zero gate: expected one final measurement, got {len(finals)}")
        return 1
    fields = ("entries", "legacy", "insert_refused", "steps", "traps")
    try:
        tokens = dict(field.split("=", 1) for field in finals[0])
        modes = [{field: int(tokens[f"mode{mode}_{field}"]) for field in fields}
                 for mode in range(4)]
    except (KeyError, ValueError) as exc:
        print(f"FAIL zero gate: invalid mode counters ({exc})")
        return 1
    for i, counts in enumerate(modes):
        print(f"SM={i & 1} ZA={i >> 1} " +
              " ".join(f"{field}={counts[field]}" for field in fields))
    valid = (all(min(counts.values()) >= 0 and counts["legacy"] == 0 and
                 counts["insert_refused"] == 0 for counts in modes) and
             all(modes[i]["entries"] > 0 and modes[i][args.path] > 0
                 for i in args.mode))
    print(("PASS" if valid else "FAIL") + " zero gate")
    return 0 if valid else 1


if __name__ == "__main__":
    raise SystemExit(main())
