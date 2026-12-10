#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Exercise restart timeout evidence using only a launcher stand-in."""

from contextlib import redirect_stderr
import io
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "integration" / "support"))
import launcher_sample  # noqa: E402


class LauncherSampleTests(unittest.TestCase):
    def test_live_child_is_sampled_beside_its_log(self) -> None:
        with (
            tempfile.TemporaryDirectory(prefix="launcher-sample-", dir=Path.cwd()) as temp,
            subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as launcher,
        ):
            try:
                log = Path(temp) / "launcher.log"
                log.touch()
                output = io.StringIO()
                with redirect_stderr(output):
                    launcher_sample.sample_launcher(launcher, log)
                report = log.with_suffix(".sample.txt")
                self.assertTrue(report.is_file(), output.getvalue())
                text = report.read_text()
                self.assertRegex(text, rf"(?m)^Process:.*\[{launcher.pid}\]")
                self.assertIn("Call graph:", text)
                self.assertIn("launcher call graph", output.getvalue())
                self.assertIsNone(launcher.poll())
            finally:
                launcher.terminate()
                launcher.wait(timeout=10)

    def test_exited_child_is_never_sampled(self) -> None:
        with subprocess.Popen([sys.executable, "-c", "pass"]) as launcher:
            launcher.wait(timeout=10)
            with mock.patch.object(launcher_sample.subprocess, "run") as sample:
                launcher_sample.sample_launcher(launcher, Path("launcher.log"))
            sample.assert_not_called()

    def test_a_sampler_timeout_does_not_replace_the_boot_failure(self) -> None:
        with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as launcher:
            try:
                with (
                    mock.patch.object(
                        launcher_sample.subprocess,
                        "run",
                        side_effect=subprocess.TimeoutExpired("sample", 8),
                    ) as sample,
                    redirect_stderr(io.StringIO()) as output,
                ):
                    launcher_sample.sample_launcher(launcher, Path("launcher.log"))
                self.assertEqual(sample.call_args.kwargs["timeout"], 8)
                self.assertIn("sample unavailable (TimeoutExpired)", output.getvalue())
                self.assertIsNone(launcher.poll())
            finally:
                launcher.terminate()
                launcher.wait(timeout=10)


if __name__ == "__main__":
    unittest.main()
