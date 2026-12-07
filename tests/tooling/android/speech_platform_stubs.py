# SPDX-License-Identifier: GPL-2.0-or-later
"""Android signatures used to compile the speech service's glue on a JVM."""

from pathlib import Path

STUBS = {
    "content/Context": """
public class Context {
    public static final int RECEIVER_NOT_EXPORTED = 4;
    public Context createDeviceProtectedStorageContext() { return this; }
    public void registerReceiver(BroadcastReceiver receiver, IntentFilter filter, int flags) {}
    public void unregisterReceiver(BroadcastReceiver receiver) {}
    public android.content.pm.PackageManager getPackageManager() { return null; }
}""",
    "content/BroadcastReceiver": """
public abstract class BroadcastReceiver {
    public abstract void onReceive(Context context, Intent intent);
}""",
    "content/Intent": """
public class Intent {
    public static final String ACTION_PACKAGE_ADDED = "added";
    public static final String ACTION_PACKAGE_CHANGED = "changed";
    public static final String ACTION_PACKAGE_REMOVED = "removed";
    public static final String ACTION_PACKAGE_REPLACED = "replaced";
    public static final String EXTRA_REPLACING = "replacing";
    public Intent(String action) {}
    public Intent setPackage(String packageName) { return this; }
    public String getAction() { return ""; }
    public boolean getBooleanExtra(String name, boolean fallback) { return fallback; }
}""",
    "content/IntentFilter": """
public class IntentFilter {
    public void addAction(String action) {}
    public void addDataScheme(String scheme) {}
    public void addDataSchemeSpecificPart(String part, int type) {}
}""",
    "content/pm/PackageManager": """
public class PackageManager {
    public static final int MATCH_DIRECT_BOOT_AWARE = 1;
    public static final int MATCH_DIRECT_BOOT_UNAWARE = 2;
    public java.util.List<Object> queryIntentServices(android.content.Intent intent, int flags) {
        return java.util.List.of();
    }
}""",
    "os/Bundle": """
public class Bundle {
    public void putInt(String key, int value) {}
}""",
    "os/ParcelFileDescriptor": """
public class ParcelFileDescriptor implements AutoCloseable {
    public static ParcelFileDescriptor dup(java.io.FileDescriptor fd) throws java.io.IOException {
        return new ParcelFileDescriptor();
    }
    public void close() throws java.io.IOException {}
}""",
    "os/PatternMatcher": """
public class PatternMatcher { public static final int PATTERN_LITERAL = 0; }""",
    "os/Process": """
public class Process { public static int myUid() { return 10001; } }""",
    "os/SystemClock": """
public class SystemClock { public static long elapsedRealtime() { return 0; } }""",
    "speech/tts/SynthesisCallback": """
public interface SynthesisCallback {
    int start(int sampleRate, int audioFormat, int channelCount);
    int audioAvailable(byte[] pcm, int offset, int length);
    int getMaxBufferSize();
    void error(int code);
    int done();
    boolean hasStarted();
}""",
    "speech/tts/SynthesisRequest": """
public class SynthesisRequest {
    public CharSequence getCharSequenceText() { return ""; }
    public String getVoiceName() { return ""; }
    public String getLanguage() { return ""; }
    public String getCountry() { return ""; }
    public String getVariant() { return ""; }
    public int getSpeechRate() { return 100; }
    public int getPitch() { return 100; }
    public int getCallerUid() { return 10002; }
}""",
    "speech/tts/TextToSpeech": """
public class TextToSpeech {
    public static final int SUCCESS = 0, ERROR = -1, ERROR_SERVICE = -4;
    public static class Engine {
        public static final String INTENT_ACTION_TTS_SERVICE = "tts";
        public static final String KEY_PARAM_RATE = "rate", KEY_PARAM_PITCH = "pitch";
    }
    public interface OnInitListener { void onInit(int status); }
    public TextToSpeech(android.content.Context context, OnInitListener listener, String engine,
            String packageName, boolean useFallback) {}
    public String getCurrentEngine() { return ""; }
    public int setLanguage(java.util.Locale locale) { return 0; }
    public int setOnUtteranceProgressListener(UtteranceProgressListener listener) { return 0; }
    public int synthesizeToFile(CharSequence text, android.os.Bundle params,
            android.os.ParcelFileDescriptor fd, String id) { return 0; }
    public int stop() { return 0; }
    public void shutdown() {}
}""",
    "speech/tts/TextToSpeechService": """
public abstract class TextToSpeechService extends android.content.Context {
    public void onCreate() {}
    public void onDestroy() {}
    protected abstract void onStop();
    protected abstract void onSynthesizeText(SynthesisRequest request, SynthesisCallback callback);
    protected abstract String[] onGetLanguage();
    protected abstract int onIsLanguageAvailable(String lang, String country, String variant);
    protected abstract int onLoadLanguage(String lang, String country, String variant);
    public int onLoadVoice(String voiceName) { return 0; }
    public int onIsValidVoiceName(String voiceName) { return 0; }
    public String onGetDefaultVoiceNameFor(String lang, String country, String variant) { return null; }
    public java.util.List<Voice> onGetVoices() { return null; }
    protected void dump(java.io.FileDescriptor fd, java.io.PrintWriter writer, String[] args) {}
}""",
    "speech/tts/UtteranceProgressListener": """
public abstract class UtteranceProgressListener {
    public abstract void onStart(String id);
    public void onBeginSynthesis(String id, int rate, int encoding, int channels) {}
    public void onAudioAvailable(String id, byte[] audio) {}
    public abstract void onDone(String id);
    public abstract void onError(String id);
    public void onStop(String id, boolean started) {}
}""",
    "speech/tts/Voice": """
public class Voice {
    public static final int QUALITY_NORMAL = 300, LATENCY_NORMAL = 300;
    public Voice(String name, java.util.Locale locale, int quality, int latency, boolean network,
            java.util.Set<String> features) {}
}""",
    "system/Os": """
public class Os {
    public static java.io.FileDescriptor memfd_create(String name, int flags) throws ErrnoException {
        return new java.io.FileDescriptor();
    }
    public static void close(java.io.FileDescriptor fd) throws ErrnoException {}
}""",
    "system/ErrnoException": """
public class ErrnoException extends Exception { private static final long serialVersionUID = 1; }""",
}


def write_stubs(root: Path) -> list[Path]:
    paths = []
    for name, body in STUBS.items():
        path = root / "android" / f"{name}.java"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"package android.{name.rsplit('/', 1)[0].replace('/', '.')};\n{body}\n")
        paths.append(path)
    return paths
