#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise speech proof verdicts without an Android guest."""

from pathlib import Path
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integration/android"))
import run_android_speech as runner


class SpeechRunnerTest(unittest.TestCase):
    def test_probe_replies_require_completed_status_records(self):
        ready = "INSTRUMENTATION_STATUS: verdict=READY\nINSTRUMENTATION_STATUS_CODE: 0\n"
        ok = (
            "INSTRUMENTATION_STATUS: token=1\n"
            "INSTRUMENTATION_STATUS: bytes=784\n"
            "INSTRUMENTATION_STATUS: verdict=PASS\n"
        )
        fail = (
            "INSTRUMENTATION_STATUS: verdict=FAIL\n"
            "INSTRUMENTATION_STATUS: diagnostic=WAV differs\n"
            "INSTRUMENTATION_STATUS: token=2\n"
            "INSTRUMENTATION_STATUS_CODE: 0\n"
        )
        self.assertEqual(runner.read_replies(ready + ok), {0: {"verdict": "READY"}})
        reports = runner.read_replies(ready + ok + "INSTRUMENTATION_STATUS_CODE: 0\n" + fail)
        self.assertEqual(reports[1]["bytes"], "784")
        self.assertEqual(reports[2]["diagnostic"], "WAV differs")
        with self.assertRaises(runner.Failure):
            runner.read_replies(ready + ready)

    def test_counters_require_numeric_complete_dump(self):
        dump = "\n" + "\n".join(f"{key}=0" for key in sorted(runner.COUNTERS))
        self.assertEqual(runner.read_counters("ACTIVITY MANAGER\n" + dump).keys(), runner.COUNTERS)
        self.assertEqual(runner.read_counters("requests=1"), {})
        with self.assertRaises(runner.Failure):
            runner.read_counters(dump + "\nrequests=3")
        with self.assertRaises(runner.Failure):
            runner.read_counters("nested=bad")

    def test_loss_paths_check_identity_and_deadline(self):
        prior = dict.fromkeys(runner.COUNTERS, 0)
        submitted = {"lastSubmissionMillis": 1000, "lastDeadlineMillis": 20000}
        for reason in ("clientReport", "deadline"):
            after = prior | {reason: 1, "engineIdentity": 1}
            end_at = 1500 if reason == "clientReport" else 21500
            self.assertEqual(runner.loss_path(prior, after, submitted, end_at, 1480, False), reason)
            with self.assertRaises(runner.Failure):
                runner.loss_path(prior, after, submitted, 21501, 1480, False)
        for reason in ("packageChange", "innerError"):
            after = prior | {reason: 1}
            self.assertEqual(runner.loss_path(prior, after, submitted, 1299, 1300, True), reason)
            with self.assertRaises(runner.Failure):
                runner.loss_path(prior, after, submitted, 3301, 1300, True)
        for unexpected in ({"engineIdentity": 2}, {"nested": 1}, {"innerError": 1}, {"clientReport": 2}):
            after = prior | {"clientReport": 1} | unexpected
            with self.assertRaises(runner.Failure):
                runner.loss_path(prior, after, submitted, 2000, 1400, False)

    def test_uptime_selection_and_policy(self):
        self.assertEqual(runner.guest_millis("48.91 390.55\n"), 48910)
        self.assertEqual(runner.node_center(
            '<hierarchy><node text="iOS voices" enabled="true" bounds="[20,40][60,80]"/></hierarchy>',
            "text", "iOS voices"), (40, 60))
        self.assertIsNone(runner.node_center("<hierarchy/>", "text", "iOS voices"))
        bad = (
            "avc: denied { find } scontext=u:r:kernarium_speech:s0:c14,c15 tcontext=u:r:other:s0",
            "avc: denied { write } scontext=u:r:untrusted_app_36:s0:c42,c56 tcontext=u:r:other:s0",
            "avc: denied { use } scontext=u:r:system_server:s0 tcontext=u:r:kernarium_speech:s0:c14,c15",
        )
        benign = (
            "avc: granted { find } scontext=u:r:kernarium_speech:s0:c14,c15 tcontext=u:r:other:s0",
            "avc: denied { find } scontext=u:r:isolated_app:s0:c14,c15 tcontext=u:r:other:s0",
        )
        self.assertEqual(runner.policy_denials("\n".join(bad + benign),
                                              "u:r:untrusted_app_36:s0:c42,c56"), list(bad))


if __name__ == "__main__":
    unittest.main()
