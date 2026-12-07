// SPDX-License-Identifier: Apache-2.0
package org.example.andarium.speechprobe;

import android.app.Activity;
import android.app.Instrumentation;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageManager;
import android.media.AudioFormat;
import android.os.Bundle;
import android.os.ParcelFileDescriptor;
import android.os.SystemClock;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.speech.tts.Voice;
import android.system.Os;
import java.io.FileDescriptor;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.Arrays;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

public final class SpeechProbe extends Instrumentation {
    private static final String ENGINE = "android.kernarium.speech";
    private static final String ESPEAK = "com.reecedunn.espeak";
    private static final String SAMPLE = "The blue train stops at the next station.";
    private static final String QUEUED =
            "This brief synthetic sentence waits behind an unrelated caller until the engine finishes its work.";
    private static final String LONG = "A blue train crosses the river before dawn. ".repeat(94);
    private static final String COMMAND = "org.example.andarium.speechprobe.COMMAND";
    private static final int FOUR_MIB = 4 * 1024 * 1024;
    private final ArrayBlockingQueue<Intent> commands = new ArrayBlockingQueue<>(1);
    private Client holder;

    @Override
    public void onCreate(Bundle args) {
        super.onCreate(args);
        start();
    }

    @Override
    public void onStart() {
        BroadcastReceiver receiver = new BroadcastReceiver() {
            @Override public void onReceive(Context context, Intent intent) {
                commands.offer(intent);
            }
        };
        Context context = getTargetContext();
        context.registerReceiver(receiver, new IntentFilter(COMMAND), Context.RECEIVER_EXPORTED);
        try {
            Bundle ready = new Bundle();
            ready.putString("verdict", "READY");
            sendStatus(0, ready);
            long deadline = SystemClock.elapsedRealtime() + TimeUnit.MINUTES.toMillis(35);
            while (SystemClock.elapsedRealtime() < deadline) {
                Intent command = commands.poll(7, TimeUnit.MINUTES);
                if (command == null || "close".equals(command.getStringExtra("mode"))) {
                    break;
                }
                Bundle reply = new Bundle();
                reply.putInt("token", command.getIntExtra("token", -1));
                try {
                    run(command.getStringExtra("mode"), reply);
                    reply.putString("verdict", "PASS");
                } catch (Exception | AssertionError problem) {
                    reply.putString("verdict", "FAIL");
                    reply.putString("diagnostic", problem.toString());
                }
                sendStatus(0, reply);
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } finally {
            if (holder != null) {
                holder.close();
            }
            context.unregisterReceiver(receiver);
            finish(Activity.RESULT_OK, new Bundle());
        }
    }

    private void run(String mode, Bundle output) throws Exception {
        switch (mode) {
            case "fresh": defaults(ESPEAK); break;
            case "selected": defaults(ENGINE); break;
            case "hold":
                if (holder != null) {
                    holder.close();
                    holder = null;
                }
                holder = new Client(getTargetContext(), ENGINE);
                break;
            case "release":
                if (holder != null) {
                    holder.close();
                    holder = null;
                }
                break;
            case "latency": latency(output); break;
            case "memfd": files(output); break;
            case "slow": slow(output); break;
            case "cold": sample(output); break;
            case "busy": busy(output, false); break;
            case "losing": busy(output, true); break;
            case "unusable": unusable(output); break;
            case "flush": flush(); break;
            case "voices": voices(output); break;
            default: throw new AssertionError("unknown speech probe mode");
        }
    }

    private static void require(boolean condition, String diagnostic) {
        if (!condition) {
            throw new AssertionError(diagnostic);
        }
    }

    private static MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException unavailable) {
            throw new AssertionError("SHA-256 unavailable", unavailable);
        }
    }

    private void defaults(String expected) throws Exception {
        try (Client client = new Client(getTargetContext(), null)) {
            require(expected.equals(client.tts.getDefaultEngine()), "wrong default engine");
            Voice voice = client.tts.getVoice();
            require(voice != null && voice.getName().endsWith("-x-espeak") == ENGINE.equals(expected),
                    "wrong engine bound for the default client");
            PackageManager pm = getTargetContext().getPackageManager();
            CharSequence label = pm.getApplicationLabel(pm.getApplicationInfo(ENGINE, 0));
            require("iOS voices".contentEquals(label), "unexpected engine label");
        }
    }

    private void latency(Bundle output) throws Exception {
        long[] directMs = new long[7];
        long[] delegatedMs = new long[7];
        try (Client direct = new Client(getTargetContext(), ESPEAK);
             Client delegated = new Client(getTargetContext(), ENGINE)) {
            direct.configure(1f, Locale.US);
            delegated.configure(1f, Locale.US);
            for (int i = 0; i < directMs.length; i++) {
                Result first = i % 2 == 0 ? direct.speak(SAMPLE, TextToSpeech.QUEUE_ADD) : null;
                if (first != null) {
                    first.success();
                }
                Result wrapped = delegated.speak(SAMPLE, TextToSpeech.QUEUE_ADD);
                wrapped.success();
                if (first == null) {
                    first = direct.speak(SAMPLE, TextToSpeech.QUEUE_ADD);
                    first.success();
                }
                require(first.bytes == wrapped.bytes && first.bytes > 0, "PCM byte count differs");
                directMs[i] = first.startedAt - first.submittedAt;
                delegatedMs[i] = wrapped.startedAt - wrapped.submittedAt;
            }
        }
        Arrays.sort(directMs);
        Arrays.sort(delegatedMs);
        int middle = directMs.length / 2;
        require(delegatedMs[middle] <= directMs[middle] + 50, "speak start exceeds direct + 50 ms");
        output.putLong("direct_ms", directMs[middle]);
        output.putLong("delegated_ms", delegatedMs[middle]);
    }

    private void files(Bundle output) throws Exception {
        try (Client direct = new Client(getTargetContext(), ESPEAK);
             Client delegated = new Client(getTargetContext(), ENGINE)) {
            direct.configure(1f, Locale.US);
            delegated.configure(1f, Locale.US);
            long directBytes = direct.file(SAMPLE, 15);
            long delegatedBytes = delegated.file(SAMPLE, 15);
            require(directBytes == delegatedBytes && delegatedBytes > 0, "memfd paths returned different counts");
            output.putLong("bytes", delegatedBytes);
        }
    }

    private void slow(Bundle output) throws Exception {
        try (Client delegated = new Client(getTargetContext(), ENGINE)) {
            delegated.configure(0.1f, Locale.US);
            output.putLong("bytes", delegated.file(LONG.substring(0, 4000), 300));
        }
    }

    private void sample(Bundle output) throws Exception {
        try (Client delegated = new Client(getTargetContext(), null);
             Client direct = new Client(getTargetContext(), ESPEAK)) {
            require(ENGINE.equals(delegated.tts.getDefaultEngine()), "speech engine is not selected");
            delegated.configure(1f, Locale.US);
            direct.configure(1f, Locale.US);
            long bytes = delegated.file(SAMPLE, 15);
            require(bytes == direct.file(SAMPLE, 15), "recovered path differs from direct");
            output.putLong("bytes", bytes);
        }
    }

    private void busy(Bundle output, boolean lose) throws Exception {
        try (Client busy = new Client(getTargetContext(), ESPEAK);
             Client delegated = new Client(getTargetContext(), null)) {
            require(ENGINE.equals(delegated.tts.getDefaultEngine()), "speech engine is not selected");
            busy.configure(0.1f, Locale.FRANCE);
            delegated.configure(1f, Locale.US);
            if (!lose) {
                // Several seconds of back-pressured playback without exhausting the next chunk's deadline.
                Result blocker = busy.speak(LONG.substring(0, 40), TextToSpeech.QUEUE_ADD);
                blocker.awaitStart();
                Result pending = delegated.speak(SAMPLE, TextToSpeech.QUEUE_ADD);
                blocker.success();
                pending.success();
                output.putLong("bytes", pending.bytes);
            } else {
                // Continuous playback keeps the single eSpeak synthesis thread occupied.
                Result blocker = busy.speak(LONG.substring(0, 500), TextToSpeech.QUEUE_ADD);
                blocker.awaitStart();
                Result pending = delegated.speak(QUEUED, TextToSpeech.QUEUE_ADD);
                pending.expectServiceError(30);
                output.putLong("error_at_ms", pending.terminalAt);
                output.putLong("submitted_ms", pending.submittedAt);
            }
        }
    }

    private void unusable(Bundle output) throws Exception {
        try (Client client = new Client(getTargetContext(), null)) {
            require(ENGINE.equals(client.tts.getDefaultEngine()), "unexpected fallback on init");
            for (int iteration = 0; iteration < 3; iteration++) {
                Result result = client.speak(SAMPLE, TextToSpeech.QUEUE_ADD);
                result.expectServiceError(3);
                require(result.terminalAt - result.submittedAt <= 2000, "unusable request took over 2 seconds");
            }
        }
        output.putInt("errors", 3);
    }

    private void flush() throws Exception {
        try (Client first = new Client(getTargetContext(), ENGINE);
             Client second = new Client(getTargetContext(), ENGINE)) {
            first.configure(1f, Locale.US);
            second.configure(1f, Locale.US);
            Result playback = second.speak(LONG.substring(0, 200), TextToSpeech.QUEUE_ADD);
            playback.awaitStart();
            Result removed = first.speak(SAMPLE, TextToSpeech.QUEUE_ADD);
            Result replacement = first.speak(SAMPLE, TextToSpeech.QUEUE_FLUSH);
            removed.await(15);
            require(removed.stops == 1 && removed.errors == 0 && removed.dones == 0,
                    "flush did not stop the first caller's previous utterance exactly once");
            playback.success();
            replacement.success();
        }
    }

    private void voices(Bundle output) throws Exception {
        try (Client direct = new Client(getTargetContext(), ESPEAK);
             Client delegated = new Client(getTargetContext(), ENGINE)) {
            Set<String> want = localeTags(direct.tts, false);
            Set<String> got = localeTags(delegated.tts, true);
            require(!want.isEmpty() && want.equals(got),
                    "locale mismatch: direct-only " + difference(want, got) + ", delegated-only "
                            + difference(got, want));
            output.putInt("voices", got.size());
        }
    }

    private static Set<String> difference(Set<String> left, Set<String> right) {
        Set<String> missing = new TreeSet<>(left);
        missing.removeAll(right);
        return missing;
    }

    private static Set<String> localeTags(TextToSpeech client, boolean wrapper) {
        Set<String> locales = new TreeSet<>();
        Set<Voice> voices = client.getVoices();
        require(voices != null, "engine provided no voice list");
        for (Voice voice : voices) {
            String tag = voice.getLocale().toLanguageTag();
            require(!wrapper || voice.getName().equals(tag + "-x-espeak"), "invalid voice name");
            locales.add(tag);
        }
        return locales;
    }

    private static final class Result {
        private final CountDownLatch started = new CountDownLatch(1);
        private final CountDownLatch terminal = new CountDownLatch(1);
        private final MessageDigest pcm = sha256();
        private final long submittedAt = SystemClock.elapsedRealtime();
        private long startedAt;
        private long terminalAt;
        private long bytes;
        private int sampleRate;
        private int channels;
        private int encoding;
        private int begins;
        private int errors;
        private int dones;
        private int stops;
        private int errorCode;
        private int lateAudio;

        synchronized void start() {
            startedAt = SystemClock.elapsedRealtime();
            started.countDown();
        }

        synchronized void begin(int rate, int format, int channelCount) {
            ++begins;
            sampleRate = rate;
            channels = channelCount;
            encoding = format;
        }

        synchronized void audio(byte[] data) {
            if (terminal.getCount() == 0) {
                ++lateAudio;
            }
            bytes += data.length;
            pcm.update(data);
        }

        synchronized void done() {
            ++dones;
            ended();
        }

        synchronized void error(int code) {
            ++errors;
            errorCode = code;
            ended();
        }

        synchronized void stopped() {
            ++stops;
            ended();
        }

        void ended() {
            terminalAt = SystemClock.elapsedRealtime();
            terminal.countDown();
        }

        void await(long seconds) throws InterruptedException {
            require(terminal.await(seconds, TimeUnit.SECONDS), "utterance did not report a terminal event");
        }

        void awaitStart() throws InterruptedException {
            require(started.await(10, TimeUnit.SECONDS), "utterance did not start");
        }

        void success() throws InterruptedException {
            await(20);
            require(dones == 1 && errors == 0 && stops == 0 && begins == 1 && bytes > 0 && lateAudio == 0,
                    "utterance was not synthesized exactly once");
        }

        void expectServiceError(int seconds) throws InterruptedException {
            await(seconds);
            SystemClock.sleep(150); // Give any duplicate terminal or stale PCM callback time to arrive.
            synchronized (this) {
                require(errors == 1 && dones == 0 && stops == 0 && lateAudio == 0
                        && errorCode == TextToSpeech.ERROR_SERVICE, "wrong service error sequence");
            }
        }

        synchronized void compareFile(FileDescriptor fd) throws Exception {
            require(dones == 1 && errors == 0 && stops == 0 && begins == 1 && bytes > 0 && lateAudio == 0,
                    "file client did not receive complete audio callbacks");
            require(sampleRate > 0 && encoding == AudioFormat.ENCODING_PCM_16BIT && channels == 1,
                    "unexpected PCM format");
            byte[] header = new byte[44]; // Android's FileSynthesisCallback writes a canonical PCM WAV.
            require(Os.pread(fd, header, 0, header.length, 0) == header.length, "missing WAV header");
            require(header[0] == 'R' && header[1] == 'I' && header[2] == 'F' && header[3] == 'F'
                    && header[36] == 'd' && header[37] == 'a' && header[38] == 't' && header[39] == 'a',
                    "unexpected WAV chunks");
            require(bytes == Os.fstat(fd).st_size - header.length, "WAV length differs from callback bytes");
            MessageDigest file = sha256();
            byte[] block = new byte[8192];
            long offset = header.length;
            while (offset < bytes + header.length) {
                int count = Os.pread(fd, block, 0, block.length, offset);
                require(count > 0, "premature end of WAV");
                file.update(block, 0, count);
                offset += count;
            }
            require(MessageDigest.isEqual(pcm.digest(), file.digest()), "WAV PCM differs from callback PCM");
        }
    }

    private static final class Client implements AutoCloseable {
        private final TextToSpeech tts;
        private final Map<String, Result> results = new HashMap<>();
        private int sequence;

        Client(Context context, String engine) throws InterruptedException {
            CountDownLatch initialized = new CountDownLatch(1);
            AtomicInteger status = new AtomicInteger();
            tts = new TextToSpeech(context, result -> {
                status.set(result);
                initialized.countDown();
            }, engine);
            try {
                require(initialized.await(10, TimeUnit.SECONDS) && status.get() == TextToSpeech.SUCCESS,
                        "engine did not initialize");
                tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                    @Override public void onStart(String id) { result(id).start(); }
                    @Override public void onDone(String id) { result(id).done(); }
                    @SuppressWarnings("deprecation")
                    @Override public void onError(String id) { result(id).error(TextToSpeech.ERROR); }
                    @Override public void onError(String id, int code) { result(id).error(code); }
                    @Override public void onStop(String id, boolean started) { result(id).stopped(); }
                    @Override public void onBeginSynthesis(String id, int rate, int encoding, int channels) {
                        result(id).begin(rate, encoding, channels);
                    }
                    @Override public void onAudioAvailable(String id, byte[] data) { result(id).audio(data); }
                });
            } catch (InterruptedException | AssertionError failure) {
                close();
                throw failure;
            }
        }

        void configure(float rate, Locale locale) {
            require(tts.setSpeechRate(rate) == TextToSpeech.SUCCESS && tts.setLanguage(locale) >= 0,
                    "voice configuration failed");
            require(tts.getVoice() != null && tts.getVoice().getLocale().getLanguage().equals(locale.getLanguage()),
                    "unexpected voice language");
        }

        synchronized Result result(String id) {
            Result result = results.get(id);
            require(result != null, "callback had an unexpected utterance ID");
            return result;
        }

        synchronized String addResult() {
            String id = Integer.toString(++sequence);
            results.put(id, new Result());
            return id;
        }

        Result speak(String text, int queue) {
            String id = addResult();
            require(tts.speak(text, queue, new Bundle(), id) == TextToSpeech.SUCCESS, "speak enqueue failed");
            return result(id);
        }

        long file(String text, int seconds) throws Exception {
            String id = addResult();
            FileDescriptor memfd = Os.memfd_create("speech-probe", 1); // MFD_CLOEXEC
            try {
                try (ParcelFileDescriptor owned = ParcelFileDescriptor.dup(memfd)) {
                    require(tts.synthesizeToFile(text, new Bundle(), owned, id) == TextToSpeech.SUCCESS,
                            "file synthesis enqueue failed");
                }
                Result result = result(id);
                result.await(seconds);
                require(result.bytes < FOUR_MIB || text.length() == 4000, "short file exceeded 4 MiB");
                result.compareFile(memfd);
                return result.bytes;
            } finally {
                Os.close(memfd);
            }
        }

        @Override public void close() {
            tts.stop();
            tts.shutdown();
        }
    }
}
