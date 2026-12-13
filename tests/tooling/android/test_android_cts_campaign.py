#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The Android CTS campaign without a guest: its tracked lists, the planner and
shards, tradefed's arguments, the resume of a campaign folder, the followup
jobs, the verdict and the aapt stand-in."""

from __future__ import annotations

import contextlib
import io
import os
import pathlib
import socket
import struct
import sys
import tempfile
import unittest
import unittest.mock
import zipfile

ROOT = pathlib.Path(__file__).resolve().parents[3]
if "--source-root" in sys.argv:
    index = sys.argv.index("--source-root")
    ROOT = pathlib.Path(sys.argv[index + 1]).resolve()
    del sys.argv[index : index + 2]
ANDROID = ROOT / "tests/integration/android"
sys.path.insert(0, str(ANDROID / "cts"))
sys.path.insert(0, str(ANDROID))

import aapt_badging  # noqa: E402
import cts_guest  # noqa: E402
import cts_list  # noqa: E402
import cts_plan  # noqa: E402
import cts_results  # noqa: E402
import cts_tradefed  # noqa: E402
import cts_verdict  # noqa: E402
import run_android_cts_campaign as runner  # noqa: E402

ARM64, ARM32 = "arm64-v8a", "armeabi-v7a"


def module(
    name,
    abi=ARM64,
    variant="-",
    group="native",
    minutes=1,
    where="mac",
    flags=(),
    filters=(),
    group_set="core",
):
    return cts_list.Module(
        name, abi, variant, group_set, group, minutes, where, tuple(flags), tuple(filters)
    )


def report(name, tests, abi=ARM64, done=True, total=None, messages=None):
    """One module as cts_results.parse_report returns it."""
    return {
        "module": name,
        "abi": abi,
        "done": done,
        "total": len(tests) if total is None else total,
        "runtime_ms": 1,
        "tests": dict(tests),
        "messages": messages
        or {test: "failed" for test, outcome in tests.items() if outcome == "F"},
    }


def ok(*modules, sigill=()):
    return {"status": "ok", "modules": list(modules), "sigill": list(sigill)}


def verdict(modules, jobs, records, known=None, platform="macos"):
    return cts_verdict.evaluate(modules, [(platform, jobs, records)], known or {})


def settle(modules, outcomes, known=None, aot=True):
    """Runs a campaign to its end: `outcomes` maps a tradefed module name to the
    outcome each job kind (and solo round) sees per test."""
    jobs = cts_plan.plan_main(modules, aot)
    records = {}
    while True:
        waiting = [job for job in jobs if job["id"] not in records and job["where"] == "mac"]
        if not waiting:
            return jobs, records
        for job in waiting:
            stage = job["kind"] if job["kind"] != "solo" else f"solo{job['round']}"
            found = []
            for unit in job["units"]:
                for name, stages in outcomes.items():
                    if cts_plan.base_name(name) != unit["module"]:
                        continue
                    tests = {
                        test: by_stage.get(stage, by_stage.get("main", "P"))
                        for test, by_stage in stages.items()
                        if "tests" not in job or [job["abi"], name, test] in job["tests"]
                    }
                    if tests:
                        found.append(report(name, tests, abi=job["abi"]))
            records[job["id"]] = ok(*found)
        jobs += cts_plan.followups(jobs, records, known or {})


class TrackedLists(unittest.TestCase):
    def test_modules_load_in_run_order_with_their_place(self):
        suite = cts_list.load_modules()
        release = cts_list.select(suite.modules, "release")
        groups = list(dict.fromkeys(m.group for m in release))
        self.assertEqual(groups[:2], ["vulkan", "graphics"])
        self.assertTrue(all(m.where == "mac" for m in release if m.group != "camera"))
        self.assertTrue(all(m.where == "device:camera" for m in release if m.group == "camera"))
        self.assertRegex(suite.tradefed_sha256, r"^[0-9a-f]{64}$")
        keys = {(m.abi, m.name) for m in suite.modules}
        self.assertTrue({(ARM32, "CtsBionicTestCases"), (ARM64, "CtsBionicTestCases")} <= keys)

    def test_a_release_runs_core_then_extended_and_unverified_gates_nothing(self):
        suite = cts_list.load_modules()
        release = cts_list.select(suite.modules, "release")
        order = [m.set for m in release]
        self.assertEqual(order, sorted(order, key=cts_list.RELEASE_SETS.index))
        self.assertEqual(set(order), set(cts_list.RELEASE_SETS))
        unverified = cts_list.select(suite.modules, "unverified")
        self.assertTrue(unverified)
        self.assertCountEqual(
            [m.key for m in cts_list.select(suite.modules, "all")],
            [m.key for m in (*release, *unverified)],
        )
        # A module whose tests restart the guest is never batched with another.
        self.assertTrue(all(m.own_guest for m in suite.modules if "reboot" in m.flags))

    def test_every_known_failure_names_a_listed_module_and_a_reason(self):
        suite = cts_list.load_modules()
        listed = {(m.abi, m.name) for m in suite.modules}
        known = cts_list.load_known()
        self.assertTrue(known)
        for (abi, name, _), reason in known.items():
            self.assertIn((abi, cts_plan.base_name(name)), listed)
            self.assertTrue(reason.strip())

    def test_malformed_rows_are_refused(self):
        header = "# suite: S\n# build: 1\n# tradefed-sha256: " + "0" * 64 + "\n"
        good = ["M", ARM64, "-", "core", "g", "1", "mac", "-", "-"]
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "modules.tsv"
            path.write_text(header + "\t".join(good) + "\n")
            self.assertEqual(len(cts_list.load_modules(path).modules), 1)
            for column, value in (
                (1, "x86"),
                (3, "all"),
                (5, "0"),
                (6, "device:radio"),
                (7, "camera,camera-blocked"),
                (7, "typo"),
                (8, "a;;b"),
            ):
                bad = list(good)
                bad[column] = value
                path.write_text(header + "\t".join(bad) + "\n")
                with self.assertRaises(cts_list.ListError, msg=value):
                    cts_list.load_modules(path)
            path.write_text(header + ("\t".join(good) + "\n") * 2)
            with self.assertRaises(cts_list.ListError):
                cts_list.load_modules(path)
            known = pathlib.Path(directory) / "known.tsv"
            for line in (
                "a\tM\tc#t\tr",
                f"{ARM64}\tM\tno-hash\tr",
                f"{ARM64}\tM\tc#t\t",
                f"{ARM64}\tM\tc#t\tr\n{ARM64}\tM\tc#t\tr",
            ):
                known.write_text(line + "\n")
                with self.assertRaises(cts_list.ListError, msg=line):
                    cts_list.load_known(known)


class Planner(unittest.TestCase):
    def setUp(self):
        self.suite = cts_list.load_modules()
        self.release = cts_list.select(self.suite.modules, "release")

    def test_every_row_is_in_exactly_one_job_of_its_own_kind(self):
        jobs = cts_plan.plan_main(self.release, True)
        planned = [unit["key"] for job in jobs for unit in job["units"]]
        self.assertCountEqual(planned, [m.key for m in self.release])
        rows = {m.key: m for m in self.release}
        for job in jobs:
            members = [rows[unit["key"]] for unit in job["units"]]
            self.assertEqual({(m.abi, m.where, m.group) for m in members}.__len__(), 1, job["id"])
            if len(members) > 1:
                self.assertFalse(
                    any(m.filters or m.own_guest or m.camera != "none" for m in members)
                )
        self.assertEqual(jobs[0]["units"][0]["module"], "CtsDeqpTestCases")

    def test_shards_partition_the_set_and_are_balanced(self):
        for count in (2, 3):
            shares = [cts_plan.shard(self.release, n, count) for n in range(1, count + 1)]
            self.assertCountEqual(
                [m.key for share in shares for m in share], [m.key for m in self.release]
            )
            loads = [sum(m.minutes for m in share) for share in shares]
            self.assertLessEqual(max(loads) - min(loads), max(m.minutes for m in self.release))
            for share in shares:
                self.assertEqual(list(share), [m for m in self.release if m in share])
        with self.assertRaises(ValueError):
            cts_plan.shard(self.release, 3, 2)


class Estimate(unittest.TestCase):
    def test_guests_take_jobs_in_list_order(self):
        jobs = [{"minutes": m, "own_guest": False} for m in (10, 10, 50)]
        boot = runner.BOOT_MINUTES
        self.assertEqual(runner.wall_minutes(jobs, 1), 70 + boot)
        # The long job starts only when a guest is free: 10 + 50.
        self.assertEqual(runner.wall_minutes(jobs, 2), 60 + boot)
        self.assertEqual(runner.wall_minutes(jobs[::-1], 2), 50 + boot)


class Ports(unittest.TestCase):
    def test_a_guest_passes_over_a_pair_another_process_holds(self):
        with unittest.mock.patch.dict(os.environ):
            os.environ.pop("GUEST_SLOT_PORT_BASE", None)
            while True:
                taken = socket.create_server(("127.0.0.1", 0))
                port = taken.getsockname()[1]
                if port < 65000:
                    break
                taken.close()
            with taken:
                adb, vnc = cts_guest.session_ports(0, port, 4)
        self.assertEqual(vnc, adb + 1)
        self.assertGreater(adb, port)
        self.assertEqual((adb - port) % 4, 0)


class Tradefed(unittest.TestCase):
    def job(self, modules, **changes):
        return {**cts_plan.plan_main(modules, True)[0], **changes}

    def test_several_modules_never_use_several_module_options(self):
        options = cts_tradefed.selection(self.job([module("A"), module("B")]))
        self.assertEqual(options, ["--include-filter", "A", "--include-filter", "B"])
        self.assertEqual(cts_tradefed.selection(self.job([module("A")])), ["--module", "A"])

    def test_filters_go_where_the_module_reads_them(self):
        deqp = module("CtsDeqpTestCases", filters=("dEQP-VK.a.*", "dEQP-VK.b.*"))
        self.assertEqual(
            cts_tradefed.selection(self.job([deqp])),
            [
                "--module",
                "CtsDeqpTestCases",
                "--module-arg",
                "CtsDeqpTestCases:include-filter:dEQP-VK.a.*",
                "--module-arg",
                "CtsDeqpTestCases:include-filter:dEQP-VK.b.*",
            ],
        )
        plain = module("CtsNetTestCases", filters=("x.Y",))
        self.assertEqual(
            cts_tradefed.selection(self.job([plain])), ["--include-filter", "CtsNetTestCases x.Y"]
        )

    def test_a_rerun_names_the_tradefed_module_and_the_test(self):
        solo = self.job([module("CtsOsTestCases")], tests=[[ARM64, "CtsOsTestCases[p]", "c.C#t"]])
        self.assertEqual(
            cts_tradefed.selection(solo), ["--include-filter", "CtsOsTestCases[p] c.C#t"]
        )
        deqp = self.job(
            [module("CtsDeqpTestCases", filters=("dEQP-VK.a.*",))],
            tests=[[ARM64, "CtsDeqpTestCases", "dEQP-VK.a.b#c"]],
        )
        self.assertIn("CtsDeqpTestCases:include-filter:dEQP-VK.a.b.c", cts_tradefed.selection(deqp))

    def test_a_leading_exclamation_mark_excludes_an_item(self):
        rest = module("CtsSecurityHostTestCases", filters=("!a.B", "!a.C"))
        self.assertEqual(
            cts_tradefed.selection(self.job([rest])),
            [
                "--module",
                "CtsSecurityHostTestCases",
                "--exclude-filter",
                "CtsSecurityHostTestCases a.B",
                "--exclude-filter",
                "CtsSecurityHostTestCases a.C",
            ],
        )
        # A rerun names its tests, so there is nothing to leave out.
        solo = self.job([rest], tests=[[ARM64, "CtsSecurityHostTestCases", "c.C#t"]])
        self.assertNotIn("--exclude-filter", cts_tradefed.selection(solo))

    def test_only_a_module_that_restarts_the_guest_may_reboot_it(self):
        still = cts_tradefed.arguments(self.job([module("A")]), "127.0.0.1:1", None)
        self.assertIn("--disable-reboot", still)
        restarting = self.job([module("B", flags=("own-guest", "reboot"))])
        self.assertNotIn(
            "--disable-reboot", cts_tradefed.arguments(restarting, "127.0.0.1:1", None)
        )

    def test_media_and_server_configuration(self):
        media = self.job([module("M", flags=("media=Name-1", "no-server-config"))])
        arguments = cts_tradefed.arguments(media, "127.0.0.1:1", pathlib.Path("/media"))
        self.assertIn("M:local-media-path:/media/Name-1", arguments)
        self.assertIn("M:has-server-side-config:false", arguments)
        with self.assertRaises(ValueError):
            cts_tradefed.arguments(media, "127.0.0.1:1", None)

    def test_the_private_adb_refuses_kill_server(self):
        with tempfile.TemporaryDirectory() as directory:
            root = pathlib.Path(directory)
            shim, suite = cts_tradefed.install_tools(root, "/bin/echo", root)
            self.assertEqual(suite, root / "cts-root")
            import subprocess

            refused = subprocess.run(
                [shim / "adb", "kill-server"], capture_output=True, text=True, timeout=30
            )
            self.assertEqual(refused.returncode, 1)
            passed = subprocess.run(
                [shim / "adb", "devices"], capture_output=True, text=True, timeout=30
            )
            self.assertEqual(passed.stdout.strip(), "devices")


class Results(unittest.TestCase):
    def test_a_report_is_read_with_its_outcomes(self):
        xml = (
            '<?xml version="1.0"?><Result><Module name="M" abi="arm64-v8a" done="false" total_tests="4" runtime="7">'
            '<TestCase name="c.C"><Test result="pass" name="a"/><Test result="fail" name="b">'
            '<Failure message="line one&#10;two"/></Test><Test result="SKIPPED" name="d"/>'
            '<Test result="ASSUMPTION_FAILURE" name="e"/></TestCase></Module></Result>'
        )
        with tempfile.TemporaryDirectory() as directory:
            path = pathlib.Path(directory) / "test_result.xml"
            path.write_text(xml)
            found = cts_results.parse_report(path)
        self.assertEqual(
            found[0]["tests"], {"c.C#a": "P", "c.C#b": "F", "c.C#d": "N", "c.C#e": "A"}
        )
        self.assertEqual(found[0]["messages"], {"c.C#b": "line one two"})
        self.assertFalse(found[0]["done"])
        self.assertEqual(cts_results.not_run(found[0]), ["c.C#d"])

    def test_illegal_instruction_signatures(self):
        for line in (
            "Fatal signal 4 (SIGILL), code 1",
            "traps: undefined instruction",
            "signal 4 (ILL_ILLOPC)",
        ):
            self.assertTrue(cts_results.illegal_instructions(line), line)
        for line in ("adb: error: closed", "signal 41 (x)", "Fatal signal 11 (SIGSEGV)"):
            self.assertFalse(cts_results.illegal_instructions(line), line)


class Followups(unittest.TestCase):
    modules = (module("M"),)

    def test_a_failure_runs_alone_twice_and_then_without_the_component(self):
        jobs, records = settle(self.modules, {"M": {"c#a": {"main": "F"}, "c#b": {"main": "P"}}})
        self.assertEqual(
            [(j["kind"], j["round"] if j["kind"] == "solo" else None, j["aot"]) for j in jobs[1:]],
            [("solo", 1, True), ("solo", 2, True), ("diagnose", None, False)],
        )
        self.assertEqual(cts_plan.followups(jobs, records, {}), [])
        result = verdict(self.modules, jobs, records)
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual(
            [(i["test"], i["state"], i["without_aot"]) for i in result["confirmed"]],
            [("c#a", "confirmed", "fail")],
        )

    def test_a_test_that_passes_alone_is_not_a_failure(self):
        for stage in ("solo1", "solo2"):
            jobs, records = settle(self.modules, {"M": {"c#a": {"main": "F", stage: "P"}}})
            result = verdict(self.modules, jobs, records)
            self.assertEqual(result["verdict"], "PASS", stage)
            self.assertEqual([i["test"] for i in result["flaky"]], ["c#a"])
            self.assertFalse(any(j["kind"] == "diagnose" for j in jobs))
        self.assertEqual(len([j for j in jobs if j["kind"] == "solo"]), 2)

    def test_a_module_that_did_not_finish_is_continued_before_its_failures_run_alone(self):
        jobs = cts_plan.plan_main(self.modules, True)
        records = {jobs[0]["id"]: ok(report("M", {"c#a": "F", "d#b": "N"}, done=False))}
        follow = cts_plan.followups(jobs, records, {})
        self.assertEqual([j["kind"] for j in follow], ["continuation"])
        self.assertEqual(follow[0]["units"][0]["filters"], ["d"])
        jobs += follow
        self.assertEqual(cts_plan.followups(jobs, records, {}), [])
        self.assertEqual(verdict(self.modules, jobs, records)["verdict"], "INCOMPLETE")
        records[follow[0]["id"]] = ok(report("M", {"d#b": "P"}))
        more = cts_plan.followups(jobs, records, {})
        self.assertEqual([(j["kind"], j["tests"]) for j in more], [("solo", [[ARM64, "M", "c#a"]])])

    def test_a_continuation_keeps_the_exclusions(self):
        modules = (module("M", filters=("!x.Y",)),)
        jobs = cts_plan.plan_main(modules, True)
        partial = report("M", {"c#a": "P", "d#b": "N", "x.Y#c": "N"}, done=False)
        follow = cts_plan.followups(jobs, {jobs[0]["id"]: ok(partial)}, {})
        self.assertEqual(follow[0]["units"][0]["filters"], ["d", "!x.Y"])
        # With only excluded items left there is nothing to continue.
        left = report("M", {"c#a": "P", "x.Y#c": "N"}, done=False)
        self.assertEqual(cts_plan.followups(jobs, {jobs[0]["id"]: ok(left)}, {}), [])

    def test_a_continuation_names_the_tests_left_of_a_class_that_ran_in_part(self):
        jobs = cts_plan.plan_main(self.modules, True)
        first = {"c#a": "P", "c#b": "F", "c#c": "N", "c#d": "N", "e#f": "N"}
        records = {jobs[0]["id"]: ok(report("M", first, done=False))}
        follow = cts_plan.followups(jobs, records, {})
        # The test that ran last is not run again ahead of the others.
        self.assertCountEqual(follow[0]["units"][0]["filters"], ["e", "c#c", "c#d"])
        jobs += follow
        records[follow[0]["id"]] = ok(report("M", {"c#c": "F", "c#d": "N", "e#f": "P"}, done=False))
        again = cts_plan.followups(jobs, records, {})
        self.assertEqual([j["units"][0]["filters"] for j in again], [["c#d"]])

    def test_a_continuation_that_ran_nothing_new_is_the_last(self):
        jobs = cts_plan.plan_main(self.modules, True)
        records = {}
        for _ in range(cts_plan.CONTINUATIONS + 2):
            for job in jobs:
                records.setdefault(job["id"], ok(report("M", {"c#a": "N"}, done=False)))
            jobs += cts_plan.followups(jobs, records, {})
        self.assertEqual(len(jobs), 2)
        self.assertEqual(verdict(self.modules, jobs, records)["verdict"], "INCOMPLETE")

    def test_continuations_that_progress_end_at_the_limit(self):
        jobs = cts_plan.plan_main(self.modules, True)
        records = {}
        count = 2 * cts_plan.CONTINUATIONS
        for _ in range(count):
            for job in jobs:
                ran = len(records)
                records.setdefault(
                    job["id"],
                    ok(report("M", {f"c#{n:02d}": "N" for n in range(ran + 1, count)}, done=False)),
                )
            jobs += cts_plan.followups(jobs, records, {})
        self.assertEqual(len(jobs), 1 + cts_plan.CONTINUATIONS)

    def test_many_tests_left_are_named_by_their_classes(self):
        found = report("M", {"c#a": "P", "c#b": "N", "c#c": "N"}, done=False)
        self.assertEqual(cts_plan.unrun_filters(found, ["c#b", "c#c"], False), ["c#b", "c#c"])
        self.assertEqual(cts_plan.unrun_filters(found, ["c#b", "c#c"], True), ["c.b", "c.c"])
        with unittest.mock.patch.object(cts_plan, "SINGLE_TESTS", 1):
            self.assertEqual(cts_plan.unrun_filters(found, ["c#b", "c#c"], False), ["c"])
            self.assertEqual(cts_plan.unrun_filters(found, ["c#b", "c#c"], True), ["c.*"])

    def test_many_failures_run_alone_in_groups(self):
        outcomes = {
            "M": {
                f"c#t{n:03d}": {"main": "F", "solo1": "P"} for n in range(cts_plan.ALONE_GROUP + 5)
            }
        }
        jobs, _ = settle(self.modules, outcomes)
        sizes = sorted(len(j["tests"]) for j in jobs if j["kind"] == "solo")
        self.assertEqual(sizes, [5, cts_plan.ALONE_GROUP])


class Verdict(unittest.TestCase):
    modules = (module("M"), module("N", group="other"))

    def passing(self, extra=None):
        return {"M": {"c#a": {"main": "P"}, **(extra or {})}, "N": {"d#b": {"main": "P"}}}

    def test_only_the_known_list_excuses_a_failure(self):
        outcomes = self.passing({"c#bad": {"main": "F"}})
        known = {(ARM64, "M", "c#bad"): "why"}
        jobs, records = settle(self.modules, outcomes, known)
        result = verdict(self.modules, jobs, records, known)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual([i["test"] for i in result["known_still_failing"]], ["c#bad"])
        for other in ({}, {(ARM32, "M", "c#bad"): "why"}, {(ARM64, "N", "c#bad"): "why"}):
            jobs, records = settle(self.modules, outcomes, other)
            self.assertEqual(verdict(self.modules, jobs, records, other)["verdict"], "FAIL", other)

    def test_a_known_failure_that_passes_is_reported_for_removal(self):
        known = {(ARM64, "M", "c#a"): "why", (ARM64, "M", "c#gone"): "why"}
        jobs, records = settle(self.modules, self.passing(), known)
        result = verdict(self.modules, jobs, records, known)
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual([i["test"] for i in result["known_now_passing"]], ["c#a"])
        self.assertEqual([i["test"] for i in result["known_not_seen"]], ["c#gone"])

    def test_an_illegal_instruction_fails_whatever_passed(self):
        jobs, records = settle(self.modules, self.passing())
        records[jobs[0]["id"]]["sigill"] = ["signal 4 (SIGILL)"]
        self.assertEqual(verdict(self.modules, jobs, records)["verdict"], "FAIL")

    def test_a_row_that_did_not_run_is_incomplete(self):
        jobs, records = settle(self.modules, self.passing())
        self.assertEqual(verdict(self.modules, jobs, records)["verdict"], "PASS")
        for broken in ({}, {jobs[0]["id"]: records[jobs[0]["id"]]}):
            self.assertEqual(verdict(self.modules, jobs, broken)["verdict"], "INCOMPLETE")
        failed = dict(records)
        failed[jobs[1]["id"]] = {"status": "guest-lost", "modules": [], "sigill": []}
        result = verdict(self.modules, jobs, failed)
        self.assertEqual(result["verdict"], "INCOMPLETE")
        self.assertEqual(result["incomplete"], ["N/arm64-v8a"])
        short = dict(records)
        short[jobs[0]["id"]] = ok(report("M", {"c#a": "P"}, total=2))
        self.assertEqual(verdict(self.modules, jobs, short)["verdict"], "INCOMPLETE")

    def test_a_device_module_is_not_run_and_a_mac_result_does_not_count(self):
        modules = (module("M"), module("Cam", where="device:camera", flags=("camera",)))
        jobs, records = settle(modules, {"M": {"c#a": {}}})
        result = verdict(modules, jobs, records)
        self.assertEqual(result["verdict"], "INCOMPLETE")
        self.assertEqual(result["by_place"], {"mac": "PASS", "device:camera": "NOT RUN"})
        self.assertEqual([i["key"] for i in result["not_run"]], ["Cam/arm64-v8a"])
        camera = next(j for j in jobs if j["where"] == "device:camera")
        records[camera["id"]] = ok(report("Cam", {"c#a": "P"}))
        self.assertEqual(verdict(modules, jobs, records)["verdict"], "INCOMPLETE")
        device = verdict(modules, jobs, records, platform="ios-device")
        self.assertEqual(device["by_place"]["device:camera"], "PASS")

    def test_the_shares_of_several_folders_give_one_verdict(self):
        first = settle([self.modules[0]], {"M": {"c#a": {}}})
        second = settle([self.modules[1]], {"N": {"d#b": {"main": "F", "solo1": "P"}}})
        alone = cts_verdict.evaluate(self.modules, [("macos", *first)], {})
        self.assertEqual(alone["verdict"], "INCOMPLETE")
        both = cts_verdict.evaluate(self.modules, [("macos", *first), ("macos", *second)], {})
        self.assertEqual(both["verdict"], "PASS")
        self.assertIn("M/arm64-v8a", cts_verdict.render({**both, "inputs": {}}))


class Resume(unittest.TestCase):
    modules = (module("M"), module("N", group="other"))

    def identity(self, **changes):
        base = {key: "x" for key in runner.SAME_RUN}
        base.update(
            platform="macos",
            aot=True,
            set="release",
            restricted=False,
            suite="S",
            modules=[m.key for m in self.modules],
        )
        base.update(changes)
        return base

    def attempt(self, name="M", status="ok", tests=None, sigill=()):
        return {
            "status": status,
            "modules": [report(name, tests or {"c#a": "P"})],
            "sigill": list(sigill),
        }

    def campaign(self, directory, **changes):
        return runner.Campaign(pathlib.Path(directory), self.identity(**changes), self.modules, {})

    def run(self, result=None):
        # The campaign's own log lines are not this suite's output.
        with contextlib.redirect_stdout(io.StringIO()):
            return super().run(result)

    def test_a_campaign_resumes_without_losing_finished_jobs(self):
        with tempfile.TemporaryDirectory() as directory:
            first = self.campaign(directory)
            job = first.claim()
            first.finish(job, self.attempt(tests={"c#a": "F"}))
            added = [j["kind"] for j in first.jobs[2:]]
            self.assertEqual(added, ["solo"])
            again = self.campaign(directory)
            self.assertEqual([j["id"] for j in again.jobs], [j["id"] for j in first.jobs])
            self.assertEqual(again.claim()["id"], first.jobs[1]["id"])
            with self.assertRaises(runner.CampaignError):
                self.campaign(directory, emulator_sha256="another")
            report_text = (pathlib.Path(directory) / "report.md").read_text()
            self.assertIn("INCOMPLETE", report_text)

    def test_an_interrupted_job_runs_again_and_an_error_twice(self):
        with tempfile.TemporaryDirectory() as directory:
            campaign = self.campaign(directory)
            job = campaign.claim()
            campaign.finish(job, self.attempt(status="interrupted"))
            self.assertEqual(campaign.claim()["id"], job["id"])
            campaign.finish(job, self.attempt(status="guest-lost"))
            self.assertEqual(campaign.claim()["id"], job["id"])
            campaign.finish(job, self.attempt(status="guest-lost"))
            self.assertEqual(campaign.records[job["id"]]["status"], "guest-lost")
            self.assertNotEqual(campaign.claim()["id"], job["id"])
            campaign.retry_errors()
            self.assertNotIn(job["id"], campaign.records)

    def test_an_illegal_instruction_stops_the_campaign_and_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            campaign = self.campaign(directory)
            job = campaign.claim()
            campaign.finish(job, self.attempt(status="guest-lost", sigill=["SIGILL"]))
            self.assertTrue(campaign.stop.is_set())
            self.assertIsNone(campaign.claim())
            self.assertEqual(campaign.evaluate()["verdict"], "FAIL")
            campaign.retry_errors()
            self.assertIn(job["id"], campaign.records)

    def test_device_jobs_are_never_claimed(self):
        with tempfile.TemporaryDirectory() as directory:
            modules = (module("Cam", where="device:camera", flags=("camera",)),)
            campaign = runner.Campaign(
                pathlib.Path(directory), self.identity(modules=["x"]), modules, {}
            )
            self.assertIsNone(campaign.claim())

    def test_the_dry_run_and_options(self):
        suite = cts_list.load_modules()
        options = runner.parse_arguments(["--dry-run", "--guests", "4"])
        text = runner.describe_plan(options, suite, "R")
        self.assertIn("main-001-CtsDeqpTestCases", text)
        self.assertIn("reported NOT RUN", text)
        # A share is taken of the modules asked for.
        names = ["CtsJniTestCases", "CtsNdkBinderTestCases"]
        asked = [word for name in names for word in ("--module", name)]
        shares = [
            runner.chosen_modules(
                runner.parse_arguments(["--dry-run", "--shard", f"{n}/2", *asked]), suite
            )
            for n in (1, 2)
        ]
        self.assertCountEqual({m.name for share in shares for m in share}, names)
        self.assertEqual(
            sum(map(len, shares)), len(cts_list.select(suite.modules, "release", names))
        )

        # A host with more guests takes several shares; they partition the set.
        def share(value):
            options = runner.parse_arguments(["--dry-run", "--shard", value])
            return [m.key for m in runner.chosen_modules(options, suite)]

        every = [m.key for m in cts_list.select(suite.modules, "release")]
        self.assertCountEqual(share("1,3/5") + share("2,4,5/5"), every)
        self.assertEqual(
            share("3,1,1/5"), [k for k in every if k in {*share("1/5"), *share("3/5")}]
        )
        mac = runner.parse_arguments(["--dry-run", "--place", "mac"])
        self.assertTrue(all(m.where == "mac" for m in runner.chosen_modules(mac, suite)))
        with contextlib.redirect_stderr(io.StringIO()):
            for bad in (
                ["--shard", "3/2", "--output", "x"],
                ["--shard", "0,1/2", "--output", "x"],
                ["--shard", "1,3/2", "--output", "x"],
                ["--shard", "1,/2", "--output", "x"],
                ["--shard", "1", "--output", "x"],
                [],
            ):
                with self.assertRaises(SystemExit):
                    runner.parse_arguments(bad)


def binary_manifest():
    """A binary AndroidManifest.xml with a UTF-16 string pool."""
    strings = [
        "manifest",
        "package",
        "org.example.test",
        "application",
        "debuggable",
        "requestLegacyExternalStorage",
        "uses-permission",
        "name",
        "a.permission",
        "label",
    ]
    pool, offsets = b"", []
    for text in strings:
        offsets.append(len(pool))
        pool += struct.pack("<H", len(text)) + text.encode("utf-16-le") + b"\0\0"
    pool += b"\0" * (-len(pool) % 4)
    start = 28 + 4 * len(strings)
    header = struct.pack("<HHIIIIII", 1, 28, start + len(pool), len(strings), 0, 0, start, 0)
    chunks = header + struct.pack(f"<{len(offsets)}I", *offsets) + pool
    none = 0xFFFFFFFF

    def element(name, attributes):
        body = struct.pack(
            "<IIIIHHHHHH", 1, none, none, strings.index(name), 20, 20, len(attributes), 0, 0, 0
        )
        for key, value_type, value in attributes:
            raw = strings.index(value) if value_type == 3 else none
            data = strings.index(value) if value_type == 3 else value
            body += struct.pack("<IIIHBBI", none, strings.index(key), raw, 8, 0, value_type, data)
        return struct.pack("<HHI", 0x0102, 16, 8 + len(body)) + body

    chunks += element("manifest", [("package", 3, "org.example.test")])
    chunks += element("uses-permission", [("name", 3, "a.permission")])
    chunks += element(
        "application",
        [
            ("debuggable", 0x12, 0xFFFFFFFF),
            ("requestLegacyExternalStorage", 0x12, 0),
            ("label", 0x01, 0x7F010000),
        ],
    )
    return struct.pack("<HHI", 3, 8, 8 + len(chunks)) + chunks


class AaptStandIn(unittest.TestCase):
    def test_badging_and_application_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            apk = pathlib.Path(directory) / "t.apk"
            with zipfile.ZipFile(apk, "w") as archive:
                archive.writestr("AndroidManifest.xml", binary_manifest())
                archive.writestr("lib/arm64-v8a/x.so", b"")
            badging = aapt_badging.badging(str(apk))
            tree = aapt_badging.application_tree(str(apk))
        self.assertIn("package: name='org.example.test'", badging)
        self.assertIn("uses-permission: name='a.permission'", badging)
        self.assertIn("application-debuggable", badging)
        self.assertIn("application-label:'org.example.test'", badging)
        self.assertIn("native-code: 'arm64-v8a'", badging)
        self.assertIn("android:debuggable=(type 0x12)0xffffffff", tree)
        self.assertIn("android:requestLegacyExternalStorage=(type 0x12)0x0", tree)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(aapt_badging.main(["dump", "permissions", "x"]), 0)
            self.assertEqual(aapt_badging.main(["link"]), 1)


if __name__ == "__main__":
    unittest.main()
