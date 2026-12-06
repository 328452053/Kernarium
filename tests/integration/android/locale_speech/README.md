<!-- SPDX-License-Identifier: Apache-2.0 -->

# Setup Wizard speech probe

The `android-locale-speech` integration row checks the visible titles, spoken
text order, deduplication, and locale spans for every language and each
selectable region list on an unsigned proof image. It reads the
`AccessibilityNodeInfo` objects through UiAutomation because XML dumps lose
the spans. It compares the rows with the guest's own locale catalog.

Build the probe with the Android SDK's public `android.jar` and `d8`. Run
these commands from this directory with an empty output directory available.

```sh
javac --release 8 -classpath "$ANDROID_JAR" -d "$OUTPUT" LocaleSpeechProbe.java
d8 --min-api 24 --lib "$ANDROID_JAR" --output "$OUTPUT" "$OUTPUT"/LocaleSpeechProbe*.class
```

Configure the [Android integration preset](../../../../docs/testing.md#opt-in-android-guest-suites)
with the proof directory as `UML_ANDROID_LOCALE_SPEECH_RELEASE` and the resulting
`classes.dex` as `UML_ANDROID_LOCALE_SPEECH_PROBE`. Run
`ctest --test-dir .build/presets/macos-android17 -R '^android-locale-speech$' --output-on-failure`
from the repository root. The runner boots an empty instance and pushes the
probe as the shell for that run.
