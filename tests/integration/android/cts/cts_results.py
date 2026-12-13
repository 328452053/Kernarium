# SPDX-License-Identifier: GPL-2.0-or-later
"""Tradefed results of an Android CTS campaign: what a job's report says, the
guest illegal-instruction signatures, and what the jobs together show."""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import re
import xml.etree.ElementTree
from collections.abc import Mapping
from pathlib import Path
from typing import Any

# A test's outcome in a job, best first: a later job of the same module (a
# continuation) that passes a test outweighs an earlier job that did not run it.
PASS, FAIL, ASSUMPTION, IGNORED, NOT_RUN = "P", "F", "A", "I", "N"
RANK = {PASS: 4, FAIL: 3, ASSUMPTION: 2, IGNORED: 1, NOT_RUN: 0}
OUTCOMES = {
    "pass": PASS,
    "fail": FAIL,
    "ASSUMPTION_FAILURE": ASSUMPTION,
    "IGNORED": IGNORED,
}
# A test tradefed gave up on, which a continuation runs again.
UNFINISHED = "failed to run to completion"
MESSAGE_CHARACTERS = 400

# A guest illegal instruction in a crash log, a console or a failure message.
SIGILL = re.compile(
    r"SIGILL|\bILL_(?:ILLOPC|ILLOPN|ILLADR|ILLTRP|PRVOPC|PRVREG|COPROC|BADSTK)\b"
    r"|Illegal instruction|undefined instruction|signal 4 \("
)


def illegal_instructions(text: str) -> list[str]:
    return [line.strip()[:300] for line in text.splitlines() if SIGILL.search(line)]


def parse_report(path: Path) -> list[dict[str, Any]]:
    """The modules of a tradefed test_result.xml: name (with its parameter),
    ABI, whether it finished, the number of tests it announced and each test's
    outcome, with the message of a failure."""
    modules: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for event, element in xml.etree.ElementTree.iterparse(path, events=("start", "end")):
        if event == "start" and element.tag == "Module":
            current = {
                "module": element.get("name", ""),
                "abi": element.get("abi", ""),
                "done": element.get("done") == "true",
                "total": int(element.get("total_tests") or 0),
                "runtime_ms": int(element.get("runtime") or 0),
                "tests": {},
                "messages": {},
            }
            modules.append(current)
        elif event == "end" and element.tag == "TestCase" and current is not None:
            case = element.get("name", "")
            for test in element.iter("Test"):
                name = f"{case}#{test.get('name', '')}"
                outcome = OUTCOMES.get(test.get("result", ""), NOT_RUN)
                current["tests"][name] = outcome
                if outcome == FAIL:
                    failure = test.find("Failure")
                    message = "" if failure is None else failure.get("message") or ""
                    current["messages"][name] = " ".join(message.split())[:MESSAGE_CHARACTERS]
            element.clear()
    return modules


def not_run(module: Mapping[str, Any]) -> list[str]:
    """The tests of one job's module that another job still has to run: those
    tradefed skipped or gave up on."""
    return [
        name
        for name, outcome in module["tests"].items()
        if outcome == NOT_RUN
        or (outcome == FAIL and UNFINISHED in module["messages"].get(name, ""))
    ]


class Union:
    """What the jobs of one module together show."""

    def __init__(self) -> None:
        self.tests: dict[str, str] = {}
        self.failed: dict[str, str] = {}
        self.total = 0

    def add(self, module: Mapping[str, Any], counts_total: bool) -> None:
        for name, outcome in module["tests"].items():
            if RANK[outcome] >= RANK[self.tests.get(name, NOT_RUN)]:
                self.tests[name] = outcome
            if outcome == FAIL:
                self.failed[name] = module["messages"].get(name, "")
        # A continuation announces only the classes it was asked for.
        if counts_total:
            self.total = max(self.total, module["total"])

    def count(self, outcome: str) -> int:
        return sum(1 for value in self.tests.values() if value == outcome)

    @property
    def complete(self) -> bool:
        return bool(self.total) and self.count(NOT_RUN) == 0 and len(self.tests) >= self.total
