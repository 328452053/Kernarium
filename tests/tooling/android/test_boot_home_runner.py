#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The boot-home runner without a guest: its readings of the event log and of `ps`, and the judgement of its steps.

run_android_boot_home.py boots a release on a fresh data disk and reads what the guest's event log, `ps`, properties
and log say about the first home activity and the 32-bit zygote. Here the readings run on text of the shapes the
guest prints, and the two steps that judge a boot run against a scripted guest that differs from the good one a
single way at a time.
"""

from __future__ import annotations

__import__("sys").dont_write_bytecode = True

import importlib.util
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parents[2]
SCRIPT = TESTS / "integration/android/run_android_boot_home.py"
SPEC = importlib.util.spec_from_file_location("run_android_boot_home", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
runner = importlib.util.module_from_spec(SPEC)
# Dataclasses resolve their annotations through sys.modules.
sys.modules[SPEC.name] = runner
SPEC.loader.exec_module(runner)

WIZARD = (
    "   12.500   630   630 I ssm_user_starting: 0\n"
    "   15.851   769  1336 I wm_set_resumed_activity: [0,org.lineageos.setupwizard/.SetupWizardActivity,realStartActivityLocked]\n"
    "   16.026   769  1336 I wm_set_resumed_activity: [0,org.lineageos.setupwizard/.WelcomeActivity,realStartActivityLocked]\n"
)
FALLBACK_THEN_LAUNCHER = (
    "    9.278   769  1336 I wm_set_resumed_activity: [0,com.android.settings/.FallbackHome,realStartActivityLocked]\n"
    "   11.997   769  1924 I wm_set_resumed_activity: [0,com.android.launcher3/.uioverrides.QuickstepLauncher,realStart]\n"
)
RELRO_ERROR = "     9.005   866   866 E WebViewLibraryLoader: can't create relro file; address space not reserved\n"
RELRO_FAILED = "     9.054   866   866 E WebViewLibraryLoader: failed to create relro file\n"
RELRO_VERBOSE = "     8.745   867   867 V WebViewLibraryLoader: RelroFileCreator (64bit = true), package: com.android.webview\n"


class FakeGuest:
    """The part of the runner's Guest that the two steps use, scripted."""

    def __init__(self, *, events: str = WIZARD, properties: dict[str, str] | None = None, zygotes: list[str] | None = None,
                 log: str = "") -> None:
        self._events = events
        self._properties = {"sys.zygote_secondary.on_demand": "1", "init.svc.zygote_secondary": "stopped",
                            **(properties or {})}
        self._zygotes = ["zygote64"] if zygotes is None else zygotes
        self._log = log
        self.boots = ["boot-1"]
        self.system_servers = ["604"]

    def boot_id(self) -> str:
        return self.boots[0]

    def shell(self, command: str, timeout: int = 0) -> str:
        return self.system_servers[0] + "\n" if command.startswith("pidof system_server") else ""

    def prop(self, name: str) -> str:
        return self._properties.get(name, "")

    def events(self) -> str:
        return self._events

    def log_text(self) -> str:
        return self._log

    def processes(self) -> list[str]:
        return self._zygotes


class ReadingTests(unittest.TestCase):
    def test_the_resumed_activities_come_in_order_with_their_time(self) -> None:
        self.assertEqual(runner.resumed(FALLBACK_THEN_LAUNCHER),
                         [(9.278, "com.android.settings/.FallbackHome"),
                          (11.997, "com.android.launcher3/.uioverrides.QuickstepLauncher")])
        self.assertEqual(runner.resumed(WIZARD)[0][1], "org.lineageos.setupwizard/.SetupWizardActivity")
        self.assertEqual(runner.resumed(""), [])

    def test_the_launcher_is_the_resumed_activity_whose_name_says_so(self) -> None:
        self.assertTrue(runner.launcher_resumed(FALLBACK_THEN_LAUNCHER))
        self.assertFalse(runner.launcher_resumed(WIZARD))
        self.assertFalse(runner.launcher_resumed(FALLBACK_THEN_LAUNCHER.split("\n")[0] + "\n"))

    def test_the_relro_errors_are_the_loaders_error_lines_and_not_its_verbose_ones(self) -> None:
        self.assertTrue(runner.RELRO_ERRORS.search(RELRO_ERROR))
        self.assertTrue(runner.RELRO_ERRORS.search(RELRO_FAILED))
        self.assertTrue(runner.RELRO_ERRORS.search(
            "W WebViewUpdateServiceImpl2: Timed out waiting for relro creation, relros started 2"))
        self.assertFalse(runner.RELRO_ERRORS.search(RELRO_VERBOSE))

    def test_an_illegal_instruction_is_found_in_either_of_its_spellings(self) -> None:
        self.assertTrue(runner.ILLEGAL.search("F libc: Fatal signal 4 (SIGILL), code 1 (ILL_ILLOPC)"))
        self.assertTrue(runner.ILLEGAL.search("kernel: Illegal instruction"))
        self.assertFalse(runner.ILLEGAL.search("I ActivityManager: Start proc 866:WebViewLoader-arm64-v8a"))


class FreshFirstHomeTests(unittest.TestCase):
    def test_the_wizard_alone_passes(self) -> None:
        self.assertIn("no fallback home", runner.fresh_first_home(FakeGuest()))

    def test_the_fallback_home_fails_even_with_the_wizard_after_it(self) -> None:
        events = FALLBACK_THEN_LAUNCHER.split("\n")[0] + "\n" + WIZARD
        with self.assertRaisesRegex(runner.Failure, "fallback home ran"):
            runner.fresh_first_home(FakeGuest(events=events))

    def test_a_fresh_disk_that_never_reaches_the_wizard_fails(self) -> None:
        with self.assertRaisesRegex(runner.Failure, "never resumed"):
            runner.fresh_first_home(FakeGuest(events=FALLBACK_THEN_LAUNCHER.split("\n")[1] + "\n"))


class NoSecondaryZygoteTests(unittest.TestCase):
    def test_the_good_boot_passes(self) -> None:
        self.assertIn("only zygote64 runs", runner.no_secondary_zygote(FakeGuest(log=RELRO_VERBOSE)))

    def test_each_deviation_fails_by_itself(self) -> None:
        cases = {
            "init does not hold": FakeGuest(properties={"sys.zygote_secondary.on_demand": ""}),
            "is running": FakeGuest(properties={"init.svc.zygote_secondary": "running"}),
            "not the 64-bit one alone": FakeGuest(zygotes=["zygote", "zygote64"]),
            "WebView relro errors": FakeGuest(log=RELRO_ERROR + RELRO_FAILED),
            "32-bit WebView relro process": FakeGuest(
                log="I ActivityManager: Start proc 866:WebViewLoader-armeabi-v7a/1037 for"),
            "illegal instruction": FakeGuest(log="F libc: Fatal signal 4 (SIGILL), code 1 (ILL_ILLOPC)"),
        }
        for what, guest in cases.items():
            with self.subTest(what=what), self.assertRaisesRegex(runner.Failure, what):
                runner.no_secondary_zygote(guest)


PS_BOOTED = (
    "  PID  PPID NAME\n"
    "  431     1 zygote64\n"
    " 1618   431 zygote64\n"
    " 1700   431 webview_zygote\n"
    "  900     1 system_server_like\n"
)


class LateInstallTests(unittest.TestCase):
    def good_guest(self) -> FakeGuest:
        return FakeGuest()

    def run_late(self, guest: FakeGuest, *, spawn_secondary: bool = True, restart: bool = False) -> str:
        def install() -> float:
            return 0.7

        def launch() -> str:
            if spawn_secondary:
                guest._zygotes = ["zygote", "zygote64"]
            if restart:
                guest.system_servers[0] = "2222"
            return "pointer_bytes=4"

        return runner.late_launch(guest, install, launch)

    def test_the_zygote_listing_counts_init_children_only(self) -> None:
        self.assertEqual(runner.zygotes_of(PS_BOOTED), ["zygote64"])
        self.assertEqual(runner.zygotes_of(PS_BOOTED + "  436     1 zygote\n"), ["zygote", "zygote64"])
        self.assertEqual(runner.zygotes_of(""), [])

    def test_a_late_install_that_starts_the_secondary_without_a_restart_passes(self) -> None:
        self.assertIn("no restart of Android", self.run_late(self.good_guest()))

    def test_a_secondary_that_ran_before_the_install_fails(self) -> None:
        with self.assertRaisesRegex(runner.Failure, "not the 64-bit one alone|before the install"):
            self.run_late(FakeGuest(zygotes=["zygote", "zygote64"]))

    def test_a_launch_that_needs_a_restart_of_android_fails(self) -> None:
        with self.assertRaisesRegex(runner.Failure, "Android restarted"):
            self.run_late(self.good_guest(), restart=True)

    def test_a_launch_that_leaves_no_secondary_fails(self) -> None:
        with self.assertRaisesRegex(runner.Failure, "32-bit zygote is not running"):
            self.run_late(self.good_guest(), spawn_secondary=False)


class RegistrationTests(unittest.TestCase):
    def test_the_runner_and_its_tooling_test_are_registered(self) -> None:
        integration = (TESTS / "integration/android/CMakeLists.txt").read_text()
        self.assertIn("NAME android-boot-home", integration)
        self.assertIn("UML_ANDROID_BOOT_HOME_RELEASE", integration)
        self.assertIn("run_android_boot_home.py", integration)
        tooling = (TESTS / "tooling/android/ToolingTests.cmake").read_text()
        self.assertIn("NAME android17-boot-home-runner", tooling)
        self.assertIn("test_boot_home_runner.py", tooling)


if __name__ == "__main__":
    unittest.main()
