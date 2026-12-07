#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the service against platform signatures and exercise its state machine on a JVM."""

from pathlib import Path
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET

from jdk_requirement import find_jdk
from speech_platform_stubs import write_stubs

HERE = Path(__file__).resolve().parent
OVERLAY = HERE.parents[2] / "android/lineage-24/overlay"
MODULE = OVERLAY / "speech"
JAVA = MODULE / "src/android/kernarium/speech"
TEST = HERE / "speech/SpeechEngineTest.java"
FIXTURE = HERE / "speech/espeak-locales.txt"
ANDROID = "{http://schemas.android.com/apk/res/android}"
ENGINE = "android.kernarium.speech"
ACTION = "android.intent.action.TTS_SERVICE"
MUTANTS = {
    "no deadline": ("if (remaining <= 0) {\n                            expire(chunk);",
                    "if (false) {\n                            expire(chunk);"),
    "no utterance id check": ("&& chunk.id.equals(id)", ""),
    "no rebuild": ("connection == Connection.SUSPECT\n                    ||",
                   "false\n                    ||"),
    "second terminal call": ("output.finished(success);", "output.finished(success);\n        output.finished(success);"),
    "past 4 MiB": ("pcm.length >= SpeechChunks.BYTE_LIMIT", "pcm.length > SpeechChunks.BYTE_LIMIT"),
}


def manifest() -> None:
    root = ET.parse(MODULE / "AndroidManifest.xml").getroot()
    assert root.attrib == {"package": ENGINE}
    assert {item.tag for item in root} == {"application", "queries"}
    assert root.find("queries/package").get(ANDROID + "name") == "com.reecedunn.espeak"
    assert root.find("queries/intent/action").get(ANDROID + "name") == ACTION
    app = root.find("application")
    assert app.attrib == {ANDROID + "label": "iOS voices", ANDROID + "directBootAware": "true",
                          ANDROID + "allowBackup": "false"}
    service, = list(app)
    assert service.tag == "service"
    assert service.attrib == {ANDROID + "name": ".SpeechService", ANDROID + "exported": "true",
                              ANDROID + "directBootAware": "true"}
    filt = service.find("intent-filter")
    assert filt.attrib == {ANDROID + "priority": "-1"}
    assert [action.get(ANDROID + "name") for action in filt.findall("action")] == [ACTION]
    assert service.find("meta-data").attrib == {ANDROID + "name": "android.speech.tts",
                                                ANDROID + "resource": "@xml/tts_engine"}
    assert ET.parse(MODULE / "res/xml/tts_engine.xml").getroot().tag == "tts-engine"


def run(tools: dict[str, str], root: Path) -> None:
    stubs = write_stubs(root / "stubs")
    sources = sorted(JAVA.glob("*.java"))
    classes = root / "classes"
    javac = [tools["javac"], "-J-Xmx160m", "--release", "17", "-Xlint:all", "-Werror", "-d", str(classes)]
    subprocess.run([*javac, *sources, *stubs, TEST], check=True, timeout=20)
    java = [tools["java"], "-Xmx128m", "-cp", str(classes), "android.kernarium.speech.SpeechEngineTest", FIXTURE]
    subprocess.run(java, check=True, timeout=8)

    engine = JAVA / "SpeechEngine.java"
    mutant = root / engine.name
    for label, (original, replacement) in MUTANTS.items():
        source = engine.read_text()
        if source.count(original) != 1:
            raise ValueError(f"cannot apply mutant {label!r} exactly once")
        mutant.write_text(source.replace(original, replacement))
        subprocess.run([*javac, "-cp", str(classes), mutant], check=True, timeout=20)
        try:
            result = subprocess.run(java, text=True, capture_output=True, timeout=2)
        except subprocess.TimeoutExpired:
            if label != "no deadline":
                raise
        else:
            if result.returncode != 1 or "AssertionError" not in result.stderr:
                raise ValueError(f"mutant {label!r} was not rejected by an assertion: {result.stderr}")
        print(f"PASS rejected mutant: {label}", flush=True)


def main() -> int:
    try:
        tools = find_jdk("speech engine", 17)
        if tools is None:
            return 77
        manifest()
        with tempfile.TemporaryDirectory(prefix="speech-engine-") as temp:
            run(tools, Path(temp))
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        print(f"speech engine test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
