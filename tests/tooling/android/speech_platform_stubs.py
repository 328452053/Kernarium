# SPDX-License-Identifier: GPL-2.0-or-later
"""Android signatures used to compile the speech service's glue on a JVM."""

from pathlib import Path

STUBS = {
    "content/Context": """
public class Context {
    public static final int RECEIVER_NOT_EXPORTED = 4;
    private BroadcastReceiver registered;
    private final android.content.pm.PackageManager packages = new android.content.pm.PackageManager();
    public Context createDeviceProtectedStorageContext() { return this; }
    public void registerReceiver(BroadcastReceiver receiver, IntentFilter filter, int flags) { registered = receiver; }
    public void unregisterReceiver(BroadcastReceiver receiver) { registered = null; }
    public void dispatchBroadcast(Intent intent) { registered.onReceive(this, intent); }
    public android.content.pm.PackageManager getPackageManager() { return packages; }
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
    private final String action;
    private boolean replacing;
    public Intent(String action) { this.action = action; }
    public Intent replacing() { replacing = true; return this; }
    public Intent setPackage(String packageName) { return this; }
    public String getAction() { return action; }
    public boolean getBooleanExtra(String name, boolean fallback) { return EXTRA_REPLACING.equals(name) ? replacing : fallback; }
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
    public boolean engineAvailable = true;
    public java.util.List<Object> queryIntentServices(android.content.Intent intent, int flags) {
        return engineAvailable ? java.util.List.of(new Object()) : java.util.List.of();
    }
}""",
    "os/Bundle": """
public class Bundle {
    private final java.util.Map<String, Integer> values = new java.util.HashMap<>();
    public void putInt(String key, int value) { values.put(key, value); }
    public int getInt(String key) { return values.getOrDefault(key, 0); }
}""",
    "os/Handler": """
public class Handler {
    public static final java.util.concurrent.BlockingQueue<Runnable> posts =
            new java.util.concurrent.LinkedBlockingQueue<>();
    public Handler(Looper looper) {}
    public boolean post(Runnable callback) { return posts.add(callback); }
} """,
    "os/Looper": """
public class Looper {
    public static Looper getMainLooper() { return new Looper(); }
} """,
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
public class SystemClock {
    public static long elapsedRealtime() { return java.util.concurrent.TimeUnit.NANOSECONDS.toMillis(System.nanoTime()); }
    public static long uptimeMillis() { return elapsedRealtime(); }
} """,
    "speech/tts/SynthesisCallback": """
public interface SynthesisCallback {
    int start(int sampleRate, int audioFormat, int channelCount);
    int audioAvailable(byte[] pcm, int offset, int length);
    int getMaxBufferSize();
    void error(int code);
    int done();
    boolean hasStarted();
    boolean hasFinished();
}""",
    "speech/tts/SynthesisRequest": """
public class SynthesisRequest {
    private final CharSequence text;
    private final int rate;
    private final int pitch;
    private final int callerUid;
    public SynthesisRequest(CharSequence text, int rate) {
        this(text, rate, 100, 10002);
    }
    public SynthesisRequest(CharSequence text, int rate, int pitch, int callerUid) {
        this.text = text;
        this.rate = rate;
        this.pitch = pitch;
        this.callerUid = callerUid;
    }
    public CharSequence getCharSequenceText() { return text; }
    public String getVoiceName() { return ""; }
    public String getLanguage() { return "eng"; }
    public String getCountry() { return "USA"; }
    public String getVariant() { return ""; }
    public int getSpeechRate() { return rate; }
    public int getPitch() { return pitch; }
    public int getCallerUid() { return callerUid; }
}""",
    "speech/tts/TextToSpeech": """
public final class TextToSpeech {
    public static final int SUCCESS = 0, ERROR = -1, STOPPED = -2, ERROR_SERVICE = -4;
    public static class Engine {
        public static final String INTENT_ACTION_TTS_SERVICE = "tts";
        public static final String KEY_PARAM_RATE = "rate", KEY_PARAM_PITCH = "pitch";
    }
    public interface OnInitListener { void onInit(int status); }
    public static final java.util.concurrent.BlockingQueue<TextToSpeech> constructed =
            new java.util.concurrent.LinkedBlockingQueue<>();
    public final java.util.concurrent.BlockingQueue<Submission> submissions =
            new java.util.concurrent.LinkedBlockingQueue<>();
    public final java.util.concurrent.BlockingQueue<Boolean> shutdowns =
            new java.util.concurrent.LinkedBlockingQueue<>();
    public final java.util.concurrent.BlockingQueue<Boolean> stops =
            new java.util.concurrent.LinkedBlockingQueue<>();
    public final java.util.concurrent.BlockingQueue<java.util.Locale> languages =
            new java.util.concurrent.LinkedBlockingQueue<>();
    public record Submission(CharSequence text, android.os.Bundle params, String id) {}
    public volatile UtteranceProgressListener progress;
    private final OnInitListener listener;
    private final String engine;
    public TextToSpeech(android.content.Context context, OnInitListener listener, String engine,
            String packageName, boolean useFallback) {
        if (useFallback) throw new AssertionError("fallback enabled");
        this.listener = listener;
        this.engine = engine;
        constructed.add(this);
    }
    public void initialize(int status) { listener.onInit(status); }
    public String getCurrentEngine() { return engine; }
    public int setLanguage(java.util.Locale locale) { languages.add(locale); return SUCCESS; }
    public int setOnUtteranceProgressListener(UtteranceProgressListener listener) {
        progress = listener;
        return SUCCESS;
    }
    public int synthesizeToFile(CharSequence text, android.os.Bundle params,
            android.os.ParcelFileDescriptor fd, String id) {
        submissions.add(new Submission(text, params, id));
        return SUCCESS;
    }
    public int stop() { stops.add(true); return SUCCESS; }
    public void shutdown() { shutdowns.add(true); }
}""",
    "speech/tts/TextToSpeechService": """
public abstract class TextToSpeechService extends android.content.Context {
    public void onCreate() {}
    public void onDestroy() {}
    protected abstract void onStop();
    protected void onStop(SynthesisRequest request) { onStop(); }
    public interface FrameworkCallback extends SynthesisCallback {
        boolean isStopped();
        int finishSynthesis(int status);
    }
    protected final boolean isSynthesisStopped(SynthesisCallback callback) {
        return ((FrameworkCallback) callback).isStopped();
    }
    protected final int finishSynthesis(SynthesisCallback callback, int status) {
        return ((FrameworkCallback) callback).finishSynthesis(status);
    }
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
    @Deprecated public abstract void onError(String id);
    public void onError(String id, int code) { onError(id); }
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
