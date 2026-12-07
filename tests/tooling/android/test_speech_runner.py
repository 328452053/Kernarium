#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise speech proof verdicts without an Android guest."""

from pathlib import Path
from contextlib import contextmanager
import io
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integration/android"))
import run_android_speech as runner

# Build 56, speech-first-logcat.log:13849 and speech-policy-logcat.log:15421.
# The framework logs this at the client process. PID and TID are fixture values.
DIRECT_BIND = "12-07 03:56:33.057  3020  612 I TextToSpeech: Sucessfully bound to com.reecedunn.espeak\n"
WRAPPER_BIND = "12-07 03:59:12.451  3020  612 I TextToSpeech: Sucessfully bound to android.kernarium.speech\n"


class SpeechRunnerTest(unittest.TestCase):
    def test_absence_uses_root_only_in_disposable_enforcing_guest(self):
        guest = Mock()
        rooted = Mock()
        rooted.su.return_value = "Success"
        probe = Mock()
        probe.await_reply.return_value = {"verdict": "READY"}
        visited = []

        @contextmanager
        def boot(options, adb, private, attempt, *, root):
            self.assertTrue(root)
            self.assertEqual(attempt, "absent")
            self.assertTrue(private.is_dir())
            visited.append(private)
            yield guest, None

        with tempfile.TemporaryDirectory() as directory:
            options = types.SimpleNamespace(work_dir=Path(directory), probe_apk=Path("probe.apk"))
            with (
                patch.object(runner, "boot", boot),
                patch.object(runner, "shell") as shell,
                patch.object(runner.root_tools, "Launch", return_value=rooted),
                patch.object(runner.root_tools, "set_up_magisk_app"),
                patch.object(runner.root_tools, "grant_shell_su", return_value="uid=0(root)") as grant,
                patch.object(runner, "install_probe"),
                patch.object(runner, "select_engine"),
                patch.object(runner, "Probe", return_value=probe),
                patch.object(runner, "stats", return_value={"nested": 0, "engineIdentity": 0}),
                patch.object(runner.guest_tools, "check_color_crashes"),
                patch.object(runner, "check_logs") as check_policy,
                patch("sys.stdout", new=io.StringIO()),
            ):
                permissive_after_grant = False

                def shell_reply(_guest, command):
                    if command == "getenforce":
                        return "Permissive" if permissive_after_grant and grant.called else "Enforcing"
                    self.assertEqual(command, f"pm list packages --user 0 {runner.ESPEAK}")
                    return ""

                shell.side_effect = shell_reply
                runner.check_absent_package(options, Path("adb"))
                rooted.su.assert_called_once_with(f"pm uninstall --user 0 {runner.ESPEAK}")
                probe.run.assert_any_call("unusable")
                check_policy.assert_not_called()
                self.assertFalse(visited[0].exists())

                rooted.su.reset_mock()
                grant.reset_mock()
                permissive_after_grant = True
                with self.assertRaisesRegex(runner.Failure, "test root must preserve"):
                    runner.check_absent_package(options, Path("adb"))
                rooted.su.assert_not_called()
                self.assertFalse(visited[1].exists())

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
        submitted = {"lastSubmissionMillis": 1000, "lastDeadlineMillis": 21000}
        result = prior | {"lastDeadlineAtMillis": 22000}
        for reason in ("clientReport", "deadline"):
            after = result | {reason: 1, "engineIdentity": 1}
            end_at = 1500 if reason == "clientReport" else 22500
            self.assertEqual(runner.loss_path(prior, after, submitted, end_at, 1480, 1550, 98, False), reason)
            with self.assertRaises(runner.Failure):
                runner.loss_path(prior, after, submitted, 22501, 1480, 1550, 98, False)
        for reason in ("packageChange", "innerError"):
            after = result | {reason: 1}
            self.assertEqual(runner.loss_path(prior, after, submitted, 1305, 1300, 4400, 98, True), reason)
            with self.assertRaises(runner.Failure):
                runner.loss_path(prior, after, submitted, 6401, 1300, 4400, 98, True)
        for unexpected in ({"engineIdentity": 2}, {"nested": 1}, {"innerError": 1}, {"clientReport": 2}):
            after = result | {"clientReport": 1} | unexpected
            with self.assertRaises(runner.Failure):
                runner.loss_path(prior, after, submitted, 2000, 1400, 1500, 98, False)
        for disable, reason in ((True, "packageChange"), (False, "clientReport")):
            with self.assertRaisesRegex(runner.Failure, "predates the loss command"):
                runner.loss_path(prior, result | {reason: 1}, submitted, 1399, 1400, 1500, 98, disable)
        with self.assertRaisesRegex(runner.Failure, "at the chunk deadline"):
            runner.loss_path(prior, result | {"deadline": 1}, submitted, 21999, 1400, 1500, 98, False)
        with self.assertRaisesRegex(runner.Failure, "unexpected duration"):
            runner.loss_path(prior, result | {"deadline": 1},
                             submitted | {"lastDeadlineMillis": 20500}, 22000, 1400, 1500, 98, False)

    def test_clock_mapping_and_pipelined_verdict(self):
        clock = runner.ClockMap(-500, -490, 0)
        clock.verify(runner.ClockMap(-499, -491, 0))
        with self.assertRaises(runner.ClockDiscontinuity):
            clock.verify(runner.ClockMap(-560, -550, 0))
        with self.assertRaises(runner.ClockDiscontinuity):
            clock.verify(runner.ClockMap(-500, -490, 20))
        before = {"chunks": 55, "deadline": 2}
        after = {"chunks": 57, "deadline": 3, "lastSubmissionMillis": 1000,
                 "lastDeadlineMillis": 8572, "lastDeadlineAtMillis": 9572}
        runner.pipeline_outcome(before, after, 40, 1000, 9650, 20000)
        with self.assertRaisesRegex(runner.Failure, "deadline window"):
            runner.pipeline_outcome(before, after, 40, 1000, 9571, 20000)
        with self.assertRaisesRegex(runner.Failure, "five seconds left"):
            runner.pipeline_outcome(before, after, 40, 1000, 9650, 13000)

    def test_bracket_requires_original_process_to_disappear(self):
        before = "before_pid=8 9\nbefore_time=48.91 390.55\nafter_time=50.21 400.05\n"
        self.assertEqual(runner.loss_bracket(before + "after_pid=\n"), (48910, 50210))
        self.assertEqual(runner.loss_bracket(before + "after_pid=10\n"), (48910, 50210))
        for bad in (before + "after_pid=8\n", before.replace("8 9", "") + "after_pid=\n", before):
            with self.assertRaises(runner.Failure):
                runner.loss_bracket(bad)

    def test_talkback_event_identifies_the_caller_and_engine(self):
        good = "12-07 03:56:40.704 522 612 I tts_speak_success: [android.kernarium.speech,10225,3020,7,eng,100,100,0,0,0]"
        self.assertTrue(runner.talkback_spoke(good, 10225, {3020}))
        self.assertFalse(runner.talkback_spoke(good, 10226, {3020}))
        self.assertFalse(runner.talkback_spoke(good, 10225, {3021}))
        self.assertFalse(runner.talkback_spoke(good.replace("android.kernarium.speech", "com.reecedunn.espeak"), 10225, {3020}))
        self.assertFalse(runner.talkback_spoke(good.replace(",7,", ",0,"), 10225, {3020}))
        self.assertTrue(runner.talkback_failed_over(DIRECT_BIND, {3020}))
        self.assertFalse(runner.talkback_failed_over(DIRECT_BIND, {3021}))
        self.assertFalse(runner.talkback_failed_over(WRAPPER_BIND, {3020}))

    def test_talkback_checks_switch_after_playback_until_disabled(self):
        events = WRAPPER_BIND
        log = Mock()
        log.mark.side_effect = lambda _: len(events) if log.mark.call_count > 1 else 0
        log.since.side_effect = lambda start, end: events[start:end]

        def set_enabled(guest, enabled):
            nonlocal events
            if not enabled:
                events += DIRECT_BIND

        with (patch.object(runner, "shell"), patch.object(runner, "talkback", side_effect=set_enabled),
              patch.object(runner, "speech_from_talkback", return_value={3020})):
            with self.assertRaisesRegex(runner.Failure, "TalkBack switched away"):
                runner.talkback_cycle(Mock(), log)
        log.mark.assert_called_with("talkback-disabled")

    def test_uptime_selection_and_policy(self):
        self.assertEqual(runner.guest_millis("48.91 390.55\n"), 48910)
        self.assertEqual(runner.node_center(
            '<hierarchy><node text="iOS voices" enabled="true" bounds="[20,40][60,80]"/></hierarchy>',
            "text", "iOS voices"), (40, 60))
        self.assertIsNone(runner.node_center("<hierarchy/>", "text", "iOS voices"))
        bad = (
            "avc: denied { find } scontext=u:r:kernarium_speech:s0:c14,c15 tcontext=u:r:other:s0 permissive=0",
            "avc: denied { write } scontext=u:r:untrusted_app_36:s0:c42,c56 tcontext=u:r:other:s0 permissive=0",
            "avc: denied { use } scontext=u:r:system_server:s0 tcontext=u:object_r:kernarium_speech:s0:c14,c15 permissive=0",
        )
        benign = (
            "avc: granted { find } scontext=u:r:kernarium_speech:s0:c14,c15 tcontext=u:r:other:s0 permissive=0",
            "avc: denied { find } scontext=u:r:isolated_app:s0:c14,c15 tcontext=u:r:other:s0 permissive=0",
            "avc: denied { find } scontext=u:r:kernarium_speech:s0:c14,c15 tcontext=u:r:other:s0 permissive=1",
            "avc: denied { write } scontext=u:r:untrusted_app_36:s0:c43,c56 tcontext=u:r:other:s0 permissive=0",
        )
        self.assertEqual(runner.policy_denials("\n".join(bad + benign),
                                              "u:r:untrusted_app_36:s0:c42,c56"), list(bad))

    def test_enforcing_audit_from_first_image(self):
        # The four observed denials, with numeric process identities replaced by fixture values.
        audit = [
            f"12-07 03:56:{stamp}   262   262 I auditd  : avc:  denied  {{ find }} for pid={pid} "
            "uid=10014 name=activity scontext=u:r:kernarium_speech:s0:c14,c256,c512,c768 "
            "tcontext=u:object_r:activity_service:s0 tclass=service_manager permissive=0"
            for stamp, pid in (("40.704", 101), ("40.707", 101), ("51.133", 102), ("51.136", 102))
        ]
        self.assertEqual(runner.policy_denials("\n".join(audit), "u:r:untrusted_app_36:s0:c42,c56"), audit)

    def test_policy_rejects_denial_during_shutdown(self):
        marker = "12-07 08:09:33.915  101  101 I TtsProof: first-rows-end-62\n"
        # Build 58's denial arrived after the row marker, with fixture identities.
        denial = (
            "12-07 08:09:34.170  102  102 I auditd  : avc:  denied  { find } for pid=103 "
            "uid=10014 name=app_function scontext=u:r:kernarium_speech:s0:c14,c256,c512,c768 "
            "tcontext=u:object_r:app_function_service:s0 tclass=service_manager permissive=0\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            options = types.SimpleNamespace(release=private, emulator=private, adb_port=1, memory="4G",
                                            boot_timeout=1)
            emulator, capture = Mock(), Mock()
            emulator.pid = 104
            emulator.poll.return_value = capture.poll.return_value = None

            def stop(process):
                self.assertIs(process, emulator)
                self.assertIsNone(capture.poll())
                emulator.poll.return_value = 0

            def drain(*, timeout):
                self.assertGreater(timeout, 0)
                self.assertEqual(emulator.poll(), 0)
                with (private / "first-logcat.log").open("a") as stream:
                    stream.write(denial)
                capture.poll.return_value = 0

            capture.wait.side_effect = drain
            with (
                patch.object(runner.subprocess, "Popen", side_effect=(emulator, capture)),
                patch.object(runner.boot_android, "parse_arguments", return_value=options),
                patch.object(runner.boot_android, "resolve_executable"),
                patch.object(runner.boot_android, "release_path"),
                patch.object(runner.boot_android, "emulator_command"),
                patch.object(runner.boot_android, "wait_for_adb"),
                patch.object(runner.boot_android, "wait_for_boot_completed", return_value=True),
                patch.object(runner.boot_android, "provision_guest"),
                patch.object(runner.boot_android, "stop_guest", side_effect=stop),
                patch.object(runner.boot_android, "disconnect_adb"),
                patch.object(runner.guest_tools, "check_color_crashes"),
            ):
                with runner.boot(options, Path("adb"), private, "first") as (_, log):
                    log.path.write_text(marker)
                    with self.assertRaisesRegex(runner.Failure, "still running"):
                        runner.check_logs(log, "")
                capture.terminate.assert_not_called()
                with self.assertRaisesRegex(runner.Failure, "SELinux denied.*app_function"):
                    runner.check_logs(log, "")


def mutants() -> None:
    global runner
    canonical = runner
    source = Path(canonical.__file__).read_text()
    cases = (
        ("end audit at the row marker", 'log.path.read_text(errors="replace"), espeak_context',
         'log.path.read_text(errors="replace").split("first-rows-end", 1)[0], espeak_context',
         "test_policy_rejects_denial_during_shutdown"),
        ("accept permissive test root",
         'shell(guest, "getenforce").strip() == "Enforcing", "test root must preserve SELinux enforcing"',
         'True, "test root must preserve SELinux enforcing"',
         "test_absence_uses_root_only_in_disposable_enforcing_guest"),
        ("process loss not required", "bool(prior) and not prior.intersection(later)", "True",
         "test_bracket_requires_original_process_to_disappear"),
        ("pre-command error allowed", "command_start <= error_at", "True",
         "test_loss_paths_check_identity_and_deadline"),
        ("trust engine-reported duration", 'submitted["lastDeadlineMillis"] == duration and ', "",
         "test_loss_paths_check_identity_and_deadline"),
        ("early deadline accepted", "expected <= error_at <= expected + 500", "error_at <= expected + 500",
         "test_loss_paths_check_identity_and_deadline"),
        ("ignore guest clock discontinuity", "self.paused != later.paused or ", "",
         "test_clock_mapping_and_pipelined_verdict"),
        ("ignore older PCM duration", "error <= start + first_audio - 5000", "True",
         "test_clock_mapping_and_pipelined_verdict"),
        ("ignore TalkBack identity", "int(caller) == uid and int(pid) in pids and ", "",
         "test_talkback_event_identifies_the_caller_and_engine"),
        ("miss the real TTS binding line", "Sucessfully bound to", "Switched to TTS engine:",
         "test_talkback_event_identifies_the_caller_and_engine"),
        ("ignore the saved TalkBack switch PID", "int(switch[1]) in pids and ", "",
         "test_talkback_event_identifies_the_caller_and_engine"),
        ("stop checking switches before TalkBack is disabled",
         '    talkback(guest, False)\n    shell(guest, f"am force-stop --user 0 {TALKBACK}")\n'
         '    check_talkback_switches(log, start, log.mark("talkback-disabled"), pids)',
         '    check_talkback_switches(log, start, log.mark("talkback-disabled"), pids)\n'
         '    talkback(guest, False)\n    shell(guest, f"am force-stop --user 0 {TALKBACK}")',
         "test_talkback_checks_switch_after_playback_until_disabled"),
        ("exactly one space in audit denial", r"\bavc:\s+denied\b", r"\bavc: denied\b",
         "test_enforcing_audit_from_first_image"),
        ("accept permissive audit", r'and re.search(r"\bpermissive=0\b", line)', "",
         "test_uptime_selection_and_policy"),
    )
    for label, original, replacement, test in cases:
        if source.count(original) != 1:
            raise AssertionError(f"cannot apply runner mutant {label!r} exactly once")
        name = "speech_runner_mutant"
        runner = types.ModuleType(name)
        sys.modules[name] = runner
        try:
            exec(compile(source.replace(original, replacement), canonical.__file__, "exec"), runner.__dict__)
            result = unittest.TextTestRunner(stream=io.StringIO()).run(SpeechRunnerTest(test))
            if len(result.failures) != 1 or result.errors:
                raise AssertionError(f"runner mutant {label!r} was not rejected by the verdict: {result.errors}")
            print(f"PASS rejected runner mutant: {label}")
        finally:
            runner = canonical
            del sys.modules[name]


if __name__ == "__main__":
    program = unittest.main(exit=False)
    if not program.result.wasSuccessful():
        sys.exit(1)
    mutants()
