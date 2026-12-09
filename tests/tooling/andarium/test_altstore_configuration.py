#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""The AltStore configuration of Andarium is Release with a few stated differences.

Config/AltStore.xcconfig includes Config/Release.xcconfig (Andarium/README.md#configurations).
The cases ask `xcodebuild -showBuildSettings` of the tracked project and bind what the
configuration is for: it differs from Release in the settings it names and no others; its
bundle identifier is Release's with ".pal" appended; it compiles the DuskEmber icon where
every other configuration compiles DuskJade; the ALTSTORE and NO_JIT conditions and the
leftover JIT string table are its alone; and it has no update notice, so Info.plist (read
through the preprocessor the way Xcode does) carries no stikdebug, altstore or sidestore
URL scheme and no update key, while Release still declares stikdebug and, where it names
an update source, the rest. The Swift files that hold the JIT surfaces leave their code
out under NO_JIT; the AltStore bundle itself is checked by the build.
"""

from __future__ import annotations

import argparse
import functools
import plistlib
import re
import shutil
import subprocess
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(".")
PROJECT = "Andarium/Andarium.xcodeproj"
SCHEMES = f"{PROJECT}/xcshareddata/xcschemes"
# A reserved example host, stated on the command line so the machine's own local file takes no part.
UPDATE_HOST = "updates.example.com"

# The settings of the application target that AltStore resolves differently from Release.
DIFFERENCES = {
    "APP_ICON_NAME",
    "ASSETCATALOG_COMPILER_APPICON_NAME",
    "BUNDLE_IDENTIFIER_SUFFIX",
    "DISTRIBUTION_CONDITIONS",
    "DISTRIBUTION_EXCLUDED_SOURCE_FILE_NAMES",
    "DISTRIBUTION_PLIST_DEFINITION",
    "EXCLUDED_SOURCE_FILE_NAMES",
    "INFOPLIST_PREPROCESSOR_DEFINITIONS",
    "PRODUCT_BUNDLE_IDENTIFIER",
    "SWIFT_ACTIVE_COMPILATION_CONDITIONS",
}

# Files that hold a JIT surface of the application; each leaves its code out under NO_JIT.
JIT_FILES = (
    "Andarium/Andarium/Live/JitDebugger.swift",
    "Andarium/Andarium/Shared/JitQuestionPanel.swift",
    "Andarium/Andarium/Shared/JitRunMark.swift",
    "Andarium/Andarium/Shared/JitStatusRow.swift",
    "GuestHost/UI/JitDisplayFrame.swift",
    "GuestHost/Sources/StikDebugLive.swift",
)


@functools.cache
def settings(target: str, configuration: str, update_host: str = "") -> dict[str, str]:
    command = [
        "xcodebuild",
        "-project",
        str(ROOT / PROJECT),
        "-target",
        target,
        "-configuration",
        configuration,
        "-showBuildSettings",
        "FEEDBACK_RECEIVER=",
        f"DEVELOPER_UPDATE_HOST={update_host}",
        f"DEVELOPER_UPDATE_PATH={'/update.json' if update_host else ''}",
    ]
    done = subprocess.run(
        command, check=True, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180
    )
    found: dict[str, str] = {}
    for line in done.stdout.splitlines():
        name, separator, value = line.strip().partition(" = ")
        if separator or name.endswith(" ="):
            found[name.removesuffix(" =")] = value
    return found


def conditions(found: dict[str, str]) -> list[str]:
    return found["SWIFT_ACTIVE_COMPILATION_CONDITIONS"].split()


def info_plist(found: dict[str, str]) -> str:
    """Info.plist as the preprocessor leaves it for this configuration's definitions."""
    definitions = [f"-D{item}" for item in found["INFOPLIST_PREPROCESSOR_DEFINITIONS"].split()]
    path = Path(found["SRCROOT"]) / found["INFOPLIST_FILE"]
    done = subprocess.run(
        ["cc", "-E", "-P", "-traditional", "-undef", "-x", "c", *definitions, str(path)],
        check=True,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.stdout


@unittest.skipUnless(shutil.which("xcodebuild") and shutil.which("cc"), "needs Xcode")
class AltStoreConfiguration(unittest.TestCase):
    def test_the_project_has_debug_release_and_altstore(self) -> None:
        done = subprocess.run(
            ["xcodebuild", "-list", "-project", str(ROOT / PROJECT)],
            check=True,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=180,
        )
        listing = done.stdout.split("Build Configurations:", 1)[1].split(
            "If no build configuration", 1
        )[0]
        self.assertEqual(sorted(listing.split()), ["AltStore", "Debug", "Release"])

    def test_altstore_is_release_with_the_named_differences_and_no_others(self) -> None:
        altstore = settings("Andarium", "AltStore")
        release = settings("Andarium", "Release")
        different = {
            name
            for name in altstore.keys() | release.keys()
            if altstore.get(name, "").replace("AltStore", "Release") != release.get(name, "")
        }
        self.assertEqual(
            different - DIFFERENCES, set(), "AltStore differs from Release in more than it names"
        )
        # And each is a real difference: the configuration is not a copy of Release.
        self.assertEqual(DIFFERENCES - different, set())

    def test_the_bundle_identifier_is_releases_with_pal_appended(self) -> None:
        release = settings("Andarium", "Release")["PRODUCT_BUNDLE_IDENTIFIER"]
        self.assertEqual(settings("Andarium", "Debug")["PRODUCT_BUNDLE_IDENTIFIER"], release)
        self.assertEqual(
            settings("Andarium", "AltStore")["PRODUCT_BUNDLE_IDENTIFIER"], release + ".pal"
        )
        self.assertEqual(
            settings("AndariumPreview", "AltStore")["PRODUCT_BUNDLE_IDENTIFIER"],
            settings("AndariumPreview", "Release")["PRODUCT_BUNDLE_IDENTIFIER"],
        )

    def test_the_altstore_conditions_are_altstores_alone(self) -> None:
        altstore = conditions(settings("Andarium", "AltStore"))
        self.assertIn("ALTSTORE", altstore)
        self.assertIn("NO_JIT", altstore)
        release = conditions(settings("Andarium", "Release"))
        self.assertEqual([item for item in altstore if item not in ("ALTSTORE", "NO_JIT")], release)
        for target, configuration in (
            ("Andarium", "Debug"),
            ("Andarium", "Release"),
            ("AndariumPreview", "Debug"),
            ("AndariumPreview", "AltStore"),
        ):
            with self.subTest(target=target, configuration=configuration):
                found = conditions(settings(target, configuration))
                self.assertNotIn("ALTSTORE", found)
                self.assertNotIn("NO_JIT", found)

    def test_the_icon_is_duskember_in_altstore_and_duskjade_everywhere_else(self) -> None:
        for target, configuration, icon, other in (
            ("Andarium", "Debug", "DuskJade", "DuskEmber"),
            ("Andarium", "Release", "DuskJade", "DuskEmber"),
            ("Andarium", "AltStore", "DuskEmber", "DuskJade"),
            ("AndariumPreview", "AltStore", "DuskJade", "DuskEmber"),
        ):
            with self.subTest(target=target, configuration=configuration):
                found = settings(target, configuration)
                self.assertEqual(found["APP_ICON_NAME"], icon)
                self.assertEqual(found["ASSETCATALOG_COMPILER_APPICON_NAME"], icon)
                excluded = found["EXCLUDED_SOURCE_FILE_NAMES"].split()
                self.assertIn(f"{other}.icon", excluded)
                self.assertNotIn(f"{icon}.icon", excluded)
                self.assertEqual(found["ASSETCATALOG_COMPILER_INCLUDE_ALL_APPICON_ASSETS"], "NO")

    def test_the_jit_strings_are_left_out_of_altstore_alone(self) -> None:
        for target, configuration, left_out in (
            ("Andarium", "Debug", False),
            ("Andarium", "Release", False),
            ("Andarium", "AltStore", True),
            ("AndariumPreview", "AltStore", False),
        ):
            with self.subTest(target=target, configuration=configuration):
                excluded = settings(target, configuration)["EXCLUDED_SOURCE_FILE_NAMES"].split()
                self.assertEqual("JIT.xcstrings" in excluded, left_out)

    def test_only_release_reads_an_update_source(self) -> None:
        release = settings("Andarium", "Release", UPDATE_HOST)
        self.assertEqual(release["UPDATE_SOURCE_HOST"], UPDATE_HOST)
        self.assertIn("UPDATE_NOTICE=1", release["INFOPLIST_PREPROCESSOR_DEFINITIONS"].split())
        for configuration in ("Debug", "AltStore"):
            with self.subTest(configuration=configuration):
                found = settings("Andarium", configuration, UPDATE_HOST)
                self.assertEqual(found.get("UPDATE_SOURCE_HOST", ""), "")
                self.assertEqual(found.get("UPDATE_LINK_HOSTS", ""), "")
                definitions = found["INFOPLIST_PREPROCESSOR_DEFINITIONS"].split()
                self.assertNotIn("UPDATE_NOTICE=1", definitions)
                self.assertIn("UPDATE_OFF=1", definitions)

    def test_altstore_info_plist_has_no_jit_scheme_no_update_scheme_and_no_update_key(self) -> None:
        text = info_plist(settings("Andarium", "AltStore", UPDATE_HOST))
        plistlib.loads(text.encode())  # well formed once the preprocessor is done
        for word in (
            "stikdebug",
            "altstore",
            "sidestore",
            "LSApplicationQueriesSchemes",
            "UpdateSourceHost",
            "UpdateSourcePath",
            "UpdateLinkHosts",
            "UpdateAppIdentifier",
        ):
            self.assertNotIn(word, text)

    def test_release_info_plist_still_declares_stikdebug_and_the_update_source(self) -> None:
        with_source = info_plist(settings("Andarium", "Release", UPDATE_HOST))
        plistlib.loads(with_source.encode())
        for word in (
            "LSApplicationQueriesSchemes",
            "stikdebug",
            "altstore",
            "sidestore",
            "UpdateSourceHost",
        ):
            self.assertIn(word, with_source)
        # With no source named, Release declares stikdebug alone, as before.
        without = info_plist(settings("Andarium", "Release"))
        self.assertIn("stikdebug", without)
        for word in ("altstore", "sidestore", "UpdateSourceHost"):
            self.assertNotIn(word, without)
        self.assertIn("stikdebug", info_plist(settings("Andarium", "Debug")))

    def test_the_jit_surfaces_leave_their_code_out_under_no_jit(self) -> None:
        for name in JIT_FILES:
            with self.subTest(name):
                lines = [line for line in (ROOT / name).read_text().splitlines() if line.strip()]
                code = [line for line in lines if not line.startswith("//")]
                self.assertEqual(code[0], "#if !NO_JIT")
                self.assertEqual(code[-1], "#endif")
                self.assertEqual(code.count("#if !NO_JIT"), 1, "one block holds the whole file")

    def test_the_altstore_scheme_profiles_and_archives_altstore_and_the_others_keep_theirs(
        self,
    ) -> None:
        def actions(name: str) -> dict[str, str]:
            tree = ET.parse(ROOT / SCHEMES / name)
            return {
                child.tag: child.get("buildConfiguration", "")
                for child in tree.getroot()
                if child.get("buildConfiguration")
            }

        altstore = actions("AndariumAltStore.xcscheme")
        self.assertEqual(altstore["ArchiveAction"], "AltStore")
        self.assertEqual(altstore["ProfileAction"], "AltStore")
        self.assertEqual(altstore["LaunchAction"], "AltStore")
        self.assertEqual(actions("Andarium.xcscheme")["ArchiveAction"], "Release")
        self.assertEqual(actions("Andarium.xcscheme")["ProfileAction"], "Release")
        # The same application is built: the scheme names the Andarium target and no other.
        text = (ROOT / SCHEMES / "AndariumAltStore.xcscheme").read_text()
        self.assertEqual(set(re.findall(r'BlueprintName = "([^"]*)"', text)), {"Andarium"})


def main() -> int:
    global ROOT
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[3])
    args, rest = parser.parse_known_args()
    ROOT = args.root
    return 0 if unittest.main(argv=[sys.argv[0], *rest], exit=False).result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
