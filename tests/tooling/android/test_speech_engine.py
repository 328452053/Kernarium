#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Build the service against platform signatures and exercise its state machine on a JVM."""

import os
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
ADAPTER_TEST = HERE / "speech/SpeechServiceTest.java"
FIXTURE = HERE / "speech/espeak-locales.txt"
ANDROID = "{http://schemas.android.com/apk/res/android}"
ENGINE = "android.kernarium.speech"
ACTION = "android.intent.action.TTS_SERVICE"
ENGINE_SOURCE = "SpeechEngine.java"
SERVICE_SOURCE = "SpeechService.java"
CHUNKS_SOURCE = "SpeechChunks.java"
VOICES_SOURCE = "SpeechVoices.java"
MUTANTS = {
    "no deadline": (ENGINE_SOURCE, "now >= chunk.deadline && end", "now < 0 && end"),
    "no utterance id check": (ENGINE_SOURCE, " || !chunk.id.equals(id)", ""),
    "no rebuild": (ENGINE_SOURCE, "connection == Connection.SUSPECT\n                    ||",
                   "false\n                    ||"),
    "second terminal call": (ENGINE_SOURCE, "Outcome outcome = wasCancelled",
                             "if (!wasCancelled) output.finished(success);\n        Outcome outcome = wasCancelled"),
    "past 4 MiB": (ENGINE_SOURCE, "pcm.length >= SpeechChunks.BYTE_LIMIT", "pcm.length > SpeechChunks.BYTE_LIMIT"),
    "cross-request stop": (ENGINE_SOURCE, "run.request == request && ", ""),
    "stop before entry ignored": (ENGINE_SOURCE, "if (output.stopped())", "if (false)"),
    "unguarded terminal dispatch": (SERVICE_SOURCE,
        "int status = finishSynthesis(callback, success ? TextToSpeech.SUCCESS : TextToSpeech.ERROR_SERVICE);",
        "int status;\n"
        "                        if (success || isSynthesisStopped(callback)) {\n"
        "                            status = finishSynthesis(callback, success ? TextToSpeech.SUCCESS : TextToSpeech.ERROR_SERVICE);\n"
        "                        } else {\n"
        "                            callback.error(TextToSpeech.ERROR_SERVICE);\n"
        "                            status = callback.done();\n"
        "                        }"),
    "started playback failure counted as completed": (SERVICE_SOURCE,
        "case TextToSpeech.SUCCESS -> success ? SpeechEngine.Outcome.COMPLETED : SpeechEngine.Outcome.FAILED;",
        "case TextToSpeech.SUCCESS -> SpeechEngine.Outcome.COMPLETED;"),
    "receiver processes transient replacement removal": (SERVICE_SOURCE,
        "intent.getBooleanExtra(Intent.EXTRA_REPLACING, false)", "false"),
    "receiver loses replacement notification": (SERVICE_SOURCE,
        "                    Intent.ACTION_PACKAGE_REPLACED.equals(intent.getAction()));", "                    false);"),
    "adapter passes zero pitch": (SERVICE_SOURCE, "Math.max(1, request.getPitch())", "request.getPitch()"),
    "adapter accepts a same-UID caller": (SERVICE_SOURCE, "request.getCallerUid() == Process.myUid()", "false"),
    "queued send not resolved": (ENGINE_SOURCE,
        "if (connection != Connection.READY || generation != chunk.generation) {\n                end(chunk, End.INNER_ERROR);",
        "if (connection != Connection.READY || generation != chunk.generation) {"),
    "FIFO worker": (ENGINE_SOURCE, "if (!draining) {", "if (true) {"),
    "cancelled text retained": (ENGINE_SOURCE, "if (pendingSend != null && pendingSend.chunk() == chunk)", "if (false)"),
    "late connection kept": (SERVICE_SOURCE, "new Handler(Looper.getMainLooper()).post(this::disconnect);", ""),
    "caller rate replaced": (ENGINE_SOURCE, "text, request.locale(), request.rate(),",
                             "text, request.locale(), budgetRate(request.rate()),"),
    "no French fallback": (VOICES_SOURCE, 'fallback = "FRA";', 'fallback = "";'),
    "case-sensitive locale": (VOICES_SOURCE, "getISO3Language().equalsIgnoreCase(language)", "getISO3Language().equals(language)"),
    "disable permanently gates retry": (ENGINE_SOURCE, "clock.millis() >= retryAt", "false"),
    "reload ignores replacement": (ENGINE_SOURCE, "replaced || (connection", "(connection"),
    "language reloaded per chunk": (SERVICE_SOURCE, "if (!locale.equals(loadedLocale))", "if (true)"),
    "empty format accepted": (ENGINE_SOURCE, "success && chunk.format != null ?", "success ?"),
    "only the draining chunk can fail the request": (ENGINE_SOURCE,
        "if (run != null && run.chunk == chunk)", "if (run != null && run.draining == chunk)"),
    "events ignore absolute time": (ENGINE_SOURCE, "\n                    || deadlineReached(chunk, comparisonTime())", ""),
    "no uptime gap rule": (ENGINE_SOURCE, "gap > 2 * CHECK_MILLIS", "gap > Long.MAX_VALUE"),
    "no markup path": (CHUNKS_SOURCE, "if (isMarkup(content))", "if (false)"),
    "plain chunks trimmed": (CHUNKS_SOURCE, "text.subSequence(offset, end)", "text.subSequence(offset, end).toString().trim()"),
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
    javac = [tools["javac"], "-J-Xmx160m", "--release", "17", "-Xlint:all", "-Werror"]
    subprocess.run([*javac, "-d", classes, *sources, *stubs, TEST, ADAPTER_TEST], check=True, timeout=20)
    java = [tools["java"], "-Xmx128m", "-cp"]
    entry = ["android.kernarium.speech.SpeechEngineTest", FIXTURE]
    subprocess.run([*java, classes, *entry], check=True, timeout=12)

    for index, (label, (name, original, replacement)) in enumerate(MUTANTS.items()):
        source = (JAVA / name).read_text()
        if source.count(original) != 1:
            raise ValueError(f"cannot apply mutant {label!r} exactly once")
        mutant_dir = root / f"mutant-{index}"
        mutant_dir.mkdir()
        mutant = mutant_dir / name
        mutant.write_text(source.replace(original, replacement))
        subprocess.run([*javac, "-d", mutant_dir, "-cp", classes, mutant], check=True, timeout=20)
        result = subprocess.run([*java, os.pathsep.join(map(str, (mutant_dir, classes))), *entry],
                                text=True, capture_output=True, timeout=10)
        if result.returncode != 1 or "AssertionError" not in result.stderr:
            raise ValueError(f"mutant {label!r} was not rejected by an assertion: {result.stderr}")
        if label == "unguarded terminal dispatch" and "engine did not reach terminal boundary" not in result.stderr:
            raise ValueError(f"mutant {label!r} failed before the stop barrier: {result.stderr}")
        print(f"PASS rejected mutant: {label}", flush=True)


def main() -> int:
    try:
        tools = find_jdk("speech engine", 17)
        if tools is None:
            return 77
        manifest()
        assert all("elapsedRealtime" not in path.read_text() for path in JAVA.glob("*.java"))
        assert "SystemClock.uptimeMillis()" in (JAVA / SERVICE_SOURCE).read_text()
        with tempfile.TemporaryDirectory(prefix="speech-engine-") as temp:
            run(tools, Path(temp))
    except (AssertionError, OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        print(f"speech engine test failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
