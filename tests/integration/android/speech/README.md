<!-- SPDX-License-Identifier: Apache-2.0 -->

# Android speech engine proof

The `android-speech-proof` row exercises speech selection, plain and markup
PCM passthrough, eSpeak NG loss and recovery, caller isolation, and TalkBack
during Direct Boot on an enforcing unsigned proof image. Its instrumentation sends
synthetic speech. A disposable enforcing boot uses the image's Magisk files
only to remove eSpeak NG for the absent-package check. The SELinux audit
covers both unrooted logcat captures through shutdown. Every boot uses the
null audio output.

Build the probe using `build-apk.sh ANDROID_ROOT OUTPUT_DIR` with the pinned
Android SDK in the build tree. Configure the
[Android integration preset](../../../../docs/testing.md#opt-in-android-guest-suites)
with the proof release as `UML_ANDROID_SPEECH_RELEASE` and
`AndariumSpeechProbe.apk` as `UML_ANDROID_SPEECH_PROBE`.
