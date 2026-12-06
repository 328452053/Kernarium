#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Check the zero gate against the measurement line's public fields."""

from pathlib import Path
import subprocess
import sys
import tempfile


def main():
    checker = Path(__file__).resolve().parents[2] / "perf/check_jit_zero_gate.py"
    counters = " ".join(
        f"mode{mode}_{field}={int(mode == 0 and field == 'entries')}"
        for mode in range(4)
        for field in ("entries", "insert_refused", "steps", "traps")
    )
    fixtures = (
        (counters, 0, "PASS zero gate"),
        (counters.replace("mode0_entries=1", "mode0_entries=0"),
         1, "FAIL zero gate"),
        (counters.replace("mode0_insert_refused=0", "mode0_insert_refused=1"),
         1, "FAIL zero gate"),
        (counters.replace("mode0_insert_refused=0", ""),
         1, "FAIL zero gate: invalid mode counters"),
    )
    with tempfile.TemporaryDirectory() as directory:
        log = Path(directory) / "measurement.log"
        for fields, expected, line in fixtures:
            log.write_text(f"JITMEAS final {fields}\n", encoding="utf-8")
            result = subprocess.run(
                [sys.executable, "-B", str(checker), str(log), "--mode", "0"],
                capture_output=True, text=True, check=False,
                stdin=subprocess.DEVNULL, timeout=5,
            )
            verdict = result.stdout.splitlines()[-1] if result.stdout else ""
            if result.returncode != expected or not verdict.startswith(line):
                raise SystemExit(f"expected {expected} / {line!r}, got "
                                 f"{result.returncode} / {result.stdout!r}")
    print("A64 JIT zero gate accepts complete counters and rejects absent execution, refusals and missing fields")


if __name__ == "__main__":
    main()
