// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.PatternMatcher;
import android.os.Process;
import android.os.SystemClock;
import android.speech.tts.SynthesisCallback;
import android.speech.tts.SynthesisRequest;
import android.speech.tts.TextToSpeech;
import android.speech.tts.TextToSpeechService;
import android.speech.tts.UtteranceProgressListener;
import android.speech.tts.Voice;
import android.system.ErrnoException;
import android.system.Os;
import java.io.FileDescriptor;
import java.io.IOException;
import java.io.PrintWriter;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

public final class SpeechService extends TextToSpeechService {
    private static final int MFD_CLOEXEC = 1; // Linux memfd_create flag absent from OsConstants.
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final ScheduledThreadPoolExecutor timers = new ScheduledThreadPoolExecutor(1);
    private final SpeechEngine engine = new SpeechEngine(this::connect, worker, timers,
            new SpeechEngine.Clock() {
                @Override
                public long millis() {
                    return SystemClock.elapsedRealtime();
                }

                @Override
                public void await(Object monitor, long millis) throws InterruptedException {
                    monitor.wait(millis);
                }
            });
    private Context storageContext;
    private final BroadcastReceiver packages = new BroadcastReceiver() {
        @Override
        public void onReceive(Context context, Intent intent) {
            if (intent.getBooleanExtra(Intent.EXTRA_REPLACING, false)
                    && !Intent.ACTION_PACKAGE_REPLACED.equals(intent.getAction())) {
                return;
            }
            PackageManager pm = context.getPackageManager();
            Intent service = new Intent(TextToSpeech.Engine.INTENT_ACTION_TTS_SERVICE)
                    .setPackage(SpeechEngine.ESPEAK);
            int flags = PackageManager.MATCH_DIRECT_BOOT_AWARE | PackageManager.MATCH_DIRECT_BOOT_UNAWARE;
            engine.packageChanged(!pm.queryIntentServices(service, flags).isEmpty());
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        storageContext = createDeviceProtectedStorageContext();
        timers.setRemoveOnCancelPolicy(true);
        IntentFilter filter = new IntentFilter();
        filter.addAction(Intent.ACTION_PACKAGE_ADDED);
        filter.addAction(Intent.ACTION_PACKAGE_CHANGED);
        filter.addAction(Intent.ACTION_PACKAGE_REMOVED);
        filter.addAction(Intent.ACTION_PACKAGE_REPLACED);
        filter.addDataScheme("package");
        filter.addDataSchemeSpecificPart(SpeechEngine.ESPEAK, PatternMatcher.PATTERN_LITERAL);
        registerReceiver(packages, filter, Context.RECEIVER_NOT_EXPORTED);
        engine.start();
    }

    private SpeechEngine.Client connect(Consumer<Boolean> initialized, SpeechEngine.Events events) {
        // The hidden constructor is the only client entry point with fallback disabled.
        TextToSpeech tts = new TextToSpeech(storageContext,
                result -> initialized.accept(result == TextToSpeech.SUCCESS),
                SpeechEngine.ESPEAK, null, false);
        tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
            @Override
            public void onStart(String id) {}

            @Override
            public void onBeginSynthesis(String id, int rate, int encoding, int channels) {
                events.begin(id, new SpeechEngine.Format(rate, encoding, channels));
            }

            @Override
            public void onAudioAvailable(String id, byte[] bytes) {
                events.audio(id, bytes);
            }

            @Override
            public void onDone(String id) {
                events.finished(id, true);
            }

            @Override
            public void onError(String id) {
                events.finished(id, false);
            }

            @Override
            public void onStop(String id, boolean started) {
                events.finished(id, false);
            }
        });
        return new SpeechEngine.Client() {
            @Override
            public boolean submit(CharSequence text, Locale locale, int rate, int pitch, String id,
                    BooleanSupplier submitted) {
                if (!SpeechEngine.ESPEAK.equals(tts.getCurrentEngine())
                        || tts.setLanguage(locale) < 0) {
                    return false;
                }
                try {
                    FileDescriptor fd = Os.memfd_create("kernarium-speech", MFD_CLOEXEC);
                    try {
                        try (ParcelFileDescriptor file = ParcelFileDescriptor.dup(fd)) {
                            Bundle params = new Bundle();
                            // Preserve integer percentages without a float round-trip through the setters.
                            params.putInt(TextToSpeech.Engine.KEY_PARAM_RATE, rate);
                            params.putInt(TextToSpeech.Engine.KEY_PARAM_PITCH, pitch);
                            return submitted.getAsBoolean()
                                    && tts.synthesizeToFile(text, params, file, id)
                                    == TextToSpeech.SUCCESS;
                        }
                    } finally {
                        Os.close(fd);
                    }
                } catch (ErrnoException | IOException ignored) {
                    return false;
                }
            }

            @Override
            public boolean stop() {
                return tts.stop() == TextToSpeech.SUCCESS;
            }

            @Override
            public void shutdown() {
                tts.shutdown();
            }

            @Override
            public String engine() {
                return tts.getCurrentEngine();
            }
        };
    }

    @Override
    public void onDestroy() {
        unregisterReceiver(packages);
        engine.close();
        worker.shutdown();
        timers.shutdownNow();
        super.onDestroy();
    }

    @Override
    protected void onStop() {
        engine.stop();
    }

    @Override
    protected void onSynthesizeText(SynthesisRequest request, SynthesisCallback callback) {
        Locale locale = SpeechVoices.byName(request.getVoiceName());
        if (locale == null) {
            locale = SpeechVoices.match(request.getLanguage(), request.getCountry(),
                    request.getVariant());
        }
        if (locale == null) {
            locale = SpeechVoices.DEFAULT;
        }
        engine.synthesize(new SpeechEngine.Request(request.getCharSequenceText(), locale,
                        Math.max(10, request.getSpeechRate()), Math.max(1, request.getPitch()),
                        request.getCallerUid() == Process.myUid()),
                new SpeechEngine.Output() {
                    @Override
                    public boolean start(SpeechEngine.Format format) {
                        return callback.start(format.sampleRate(), format.encoding(),
                                format.channels()) == TextToSpeech.SUCCESS;
                    }

                    @Override
                    public boolean audio(byte[] pcm, BooleanSupplier cancelled) {
                        int max = Math.min(SpeechChunks.BUFFER_SIZE, callback.getMaxBufferSize());
                        for (int offset = 0; offset < pcm.length; offset += max) {
                            int length = Math.min(max, pcm.length - offset);
                            if (cancelled.getAsBoolean()
                                    || callback.audioAvailable(pcm, offset, length) != TextToSpeech.SUCCESS) {
                                return false;
                            }
                        }
                        return true;
                    }

                    @Override
                    public void finished(boolean success) {
                        if (success) {
                            callback.done();
                        } else {
                            callback.error(TextToSpeech.ERROR_SERVICE);
                            // Android 17 dispatches the recorded error from done(). The service
                            // base class invokes it on return once synthesis has started.
                            if (!callback.hasStarted()) {
                                callback.done();
                            }
                        }
                    }
                });
    }

    @Override
    protected String[] onGetLanguage() {
        return new String[] {"eng", "USA", ""};
    }

    @Override
    protected int onIsLanguageAvailable(String lang, String country, String variant) {
        return SpeechVoices.availability(lang, country, variant);
    }

    @Override
    protected int onLoadLanguage(String lang, String country, String variant) {
        return onIsLanguageAvailable(lang, country, variant);
    }

    @Override
    public int onLoadVoice(String voiceName) {
        return onIsValidVoiceName(voiceName);
    }

    @Override
    public int onIsValidVoiceName(String voiceName) {
        return SpeechVoices.byName(voiceName) != null ? TextToSpeech.SUCCESS : TextToSpeech.ERROR;
    }

    @Override
    public String onGetDefaultVoiceNameFor(String lang, String country, String variant) {
        Locale locale = SpeechVoices.match(lang, country, variant);
        return locale == null ? null : SpeechVoices.name(locale);
    }

    @Override
    public List<Voice> onGetVoices() {
        return SpeechVoices.LOCALES.stream()
                .map(locale -> new Voice(SpeechVoices.name(locale), locale, Voice.QUALITY_NORMAL,
                        Voice.LATENCY_NORMAL, false, Set.of()))
                .toList();
    }

    @Override
    protected void dump(FileDescriptor fd, PrintWriter writer, String[] args) {
        engine.dump(writer);
    }
}
