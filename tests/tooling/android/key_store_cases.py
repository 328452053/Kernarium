# SPDX-License-Identifier: GPL-2.0-or-later
"""The cases of tests/support/android/key_store_refusal_cases.txt, which the tools' reader of a
guest folder and the launcher's (tests/unit/block/android_identity_tests.cpp) are both tested
against."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

from dataclasses import dataclass
from pathlib import Path

CASES = Path(__file__).resolve().parents[2] / "support/android/key_store_refusal_cases.txt"


@dataclass(frozen=True)
class Name:
    name: str
    locked: bool


@dataclass(frozen=True)
class Record:
    name: str
    tools_locked: bool
    launcher_recognises: bool
    content: bytes


def read() -> tuple[list[Name], list[Record]]:
    names: list[Name] = []
    records: list[Record] = []
    for line in CASES.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        kind, rest = line.split(" ", 1)
        if kind == "name":
            name, locked = rest.split(" ")
            assert locked in ("yes", "no"), line
            names.append(Name(name, locked == "yes"))
        elif kind == "record":
            name, tools, launcher, text = rest.split(" ", 3)
            assert tools in ("locked", "free") and launcher in ("tools", "unrecognised"), line
            content = bytes.fromhex(text[4:]) if text.startswith("hex:") else text.encode("utf-8")
            records.append(Record(name, tools == "locked", launcher == "tools", content))
        else:
            raise AssertionError(line)
    assert len(names) > 5 and len(records) > 20
    return names, records
