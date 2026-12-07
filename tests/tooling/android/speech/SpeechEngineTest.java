// SPDX-License-Identifier: GPL-2.0-or-later
package android.kernarium.speech;

import java.io.PrintWriter;
import java.io.StringWriter;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.ScheduledThreadPoolExecutor;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

public final class SpeechEngineTest {
    private static final SpeechEngine.Format PCM = new SpeechEngine.Format(22050, 2, 1);
    private static final String SAMPLE = "A synthetic string to exercise the Android speech engine.";
    private static final long DEADLINE = 12215; // ceil(3 × 57 ÷ 14 × 1000)

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    private static final class Output implements SpeechEngine.Output {
        int begin;
        int bytes;
        int terminal;
        boolean success;

        @Override public boolean start(SpeechEngine.Format format) {
            check(PCM.equals(format), "format");
            ++begin;
            return true;
        }
        @Override public boolean audio(byte[] pcm, BooleanSupplier cancelled) {
            check(!cancelled.getAsBoolean() && begin == 1, "audio outside active synthesis");
            bytes += pcm.length;
            return true;
        }
        @Override public void finished(boolean succeeded) {
            check(++terminal == 1, "second terminal call");
            success = succeeded;
        }
    }

    private static final class Rig implements AutoCloseable, SpeechEngine.Clock, SpeechEngine.ClientFactory {
        final ScheduledThreadPoolExecutor timers = new ScheduledThreadPoolExecutor(1);
        final SpeechEngine engine = new SpeechEngine(this, Runnable::run, timers, this);
        final List<String> ids = new ArrayList<>();
        long now;
        int connects;
        int disconnects;
        int stops;
        boolean stopResult = true;
        Consumer<Boolean> init;
        Boolean initResult = true;
        SpeechEngine.Events events;
        SpeechEngine.Events oldEvents;
        Consumer<String> submit = id -> {
            events.begin(id, PCM);
            events.audio(id, new byte[12]);
            events.finished(id, true);
        };
        boolean accept = true;
        Runnable await;

        @Override public long millis() { return now; }

        @Override public void await(Object monitor, long millis) {
            check(millis > 0, "wait attempted at or after the deadline");
            Runnable action = await;
            await = null;
            if (action == null) {
                now += millis;
            } else {
                action.run();
            }
        }

        @Override public SpeechEngine.Client connect(Consumer<Boolean> initialized, SpeechEngine.Events listener) {
            ++connects;
            init = initialized;
            oldEvents = events;
            events = listener;
            if (initResult != null) {
                init.accept(initResult);
            }
            return new SpeechEngine.Client() {
                @Override public boolean submit(CharSequence text, Locale locale, int rate, int pitch,
                        String id, BooleanSupplier submitted) {
                    ids.add(id);
                    check(locale.equals(Locale.US) && pitch == 93, "inner arguments");
                    check(submitted.getAsBoolean(), "chunk was already cancelled");
                    submit.accept(id);
                    return accept;
                }
                @Override public boolean stop() { ++stops; return stopResult; }
                @Override public void shutdown() { ++disconnects; }
                @Override public String engine() { return SpeechEngine.ESPEAK; }
            };
        }

        Output request() { return request(SAMPLE, 100, false); }

        Output request(CharSequence text, int rate, boolean nested) {
            Output output = new Output();
            engine.synthesize(new SpeechEngine.Request(text, Locale.US, rate, 93, nested), output);
            return output;
        }

        long counter(String key) {
            StringWriter text = new StringWriter();
            engine.dump(new PrintWriter(text));
            check(!text.toString().contains(SAMPLE) && !text.toString().contains(SpeechEngine.ESPEAK),
                    "dump disclosed synthesis input or package");
            for (String entry : text.toString().split("\\s+")) {
                check(entry.matches("[a-zA-Z]+=[0-9]+"), "dump contained a nonnumeric value");
                if (entry.startsWith(key + "=")) {
                    return Long.parseLong(entry.substring(key.length() + 1));
                }
            }
            throw new AssertionError("missing " + key);
        }

        @Override public void close() {
            engine.close();
            timers.shutdownNow();
        }
    }

    private static void speechChunks() {
        String text = "An opening sentence with enough words. A clause with a comma, then another clause. "
                .repeat(72).substring(0, 4000);
        for (int rate : new int[] {10, 20, 50, 99, 100, 200, 600}) {
            SpeechChunks chunks = new SpeechChunks(text, Locale.US, rate);
            StringBuilder recovered = new StringBuilder();
            while (chunks.hasNext()) {
                CharSequence chunk = chunks.next();
                check(chunk.length() <= Math.max(30, Math.min(rate, 100) * 3), "chunk is too long");
                check(chunk.length() >= 30 || !chunks.hasNext(), "nonfinal chunk below the floor");
                recovered.append(chunk);
                check(recovered.length() <= text.length(), "chunker failed to advance");
            }
            check(text.contentEquals(recovered), "chunks did not reconstruct the input");
        }
        String first = "An opening sentence with enough words. ";
        check(new SpeechChunks(first + "x".repeat(400), Locale.US, 50).next().equals(first),
                "sentence break");
        String clause = "An opening clause with enough words,";
        check(new SpeechChunks(clause + "x".repeat(400), Locale.US, 50).next().equals(clause),
                "clause break");
        check(new SpeechChunks("x".repeat(29) + "😀more", Locale.US, 10).next().length() == 29,
                "must not divide a surrogate pair");
        check(SpeechChunks.deadlineMillis(1, 600) == 2000, "deadline floor");
        check(SpeechChunks.deadlineMillis(30, 10) == 64286, "slow deadline");
        check(SpeechChunks.deadlineMillis(SAMPLE.length(), 100) == DEADLINE, "fixture deadline");
    }

    private static void deadlineAndStaleId() {
        try (Rig rig = new Rig()) {
            rig.engine.start();
            rig.submit = id -> {};
            rig.await = () -> {
                rig.now = DEADLINE - 1;
                check(rig.counter("deadline") == 0 && rig.stops == 0, "early deadline");
                rig.await = () -> {
                    check(rig.stops == 0, "deadline fired one millisecond early");
                    ++rig.now;
                };
            };
            Output timedOut = rig.request();
            check(timedOut.terminal == 1 && !timedOut.success && rig.now == DEADLINE, "deadline terminal");
            check(rig.stops == 1 && rig.counter("deadline") == 1, "timeout stop and counter");
            String staleId = rig.ids.get(0);
            rig.submit = id -> {
                rig.oldEvents.begin(staleId, PCM);
                rig.oldEvents.audio(staleId, new byte[100]);
                rig.oldEvents.finished(staleId, false);
                rig.events.begin(id, PCM);
                rig.events.audio(id, new byte[8]);
                rig.events.finished(id, true);
            };
            Output rebuilt = rig.request();
            check(rebuilt.success && rebuilt.terminal == 1 && rebuilt.bytes == 8, "stale callbacks or failed rebuild");
            check(rig.connects == 2 && rig.disconnects == 1 && rig.counter("rebuilds") == 1,
                    "next request must rebuild once");
        }
    }

    private static void lostAndCancelled() {
        try (Rig rig = new Rig()) {
            rig.engine.start();
            rig.submit = id -> {
                rig.events.begin(id, PCM);
                rig.events.audio(id, new byte[8]);
                rig.events.finished(id, true);
                rig.accept = false;
            };
            // The first terminal outcome is success even if a subsequent cue says error.
            Output first = rig.request();
            check(first.success && first.bytes == 8, "committed chunk changed outcome");
            rig.accept = true;
            rig.submit = id -> {
                if (rig.ids.size() % 2 == 0) {
                    rig.events.begin(id, PCM);
                    rig.events.audio(id, new byte[8]);
                    rig.events.finished(id, true);
                } else {
                    rig.accept = false;
                }
            };
            Output error = rig.request("x".repeat(350), 100, false);
            check(!error.success && error.terminal == 1 && error.bytes == 8 && rig.now == 0,
                    "inner error must dispatch immediately after the preceding audio");
            check(rig.counter("innerError") == 1, "inner error counter");
        }

        for (String ending : List.of("packageChange", "clientReport", "cancelled")) {
            try (Rig rig = new Rig()) {
                rig.engine.start();
                rig.submit = id -> {};
                rig.await = () -> {
                    switch (ending) {
                        case "packageChange" -> rig.engine.packageChanged(false);
                        case "clientReport" -> rig.events.finished(rig.ids.get(0), false);
                        case "cancelled" -> rig.engine.stop();
                        default -> throw new AssertionError(ending);
                    }
                };
                Output output = rig.request();
                check(output.terminal == (ending.equals("cancelled") ? 0 : 1) && !output.success,
                        "wrong terminal outcome for " + ending);
                rig.events.finished(rig.ids.get(0), true);
                rig.now = DEADLINE + 1;
                check(rig.counter(ending) == 1 && rig.counter("deadline") == 0,
                        "ending repeated after a late callback");
                if (ending.equals("cancelled")) {
                    check(rig.stops == 1, "cancel did not stop the inner job");
                }
            }
        }
    }

    private static void unavailable() {
        try (Rig rig = new Rig()) {
            rig.initResult = false;
            rig.engine.start();
            check(!rig.request().success && rig.connects == 2 && rig.now == 0,
                    "initial client error must be rebuilt by the first request");
            check(!rig.request().success && rig.connects == 2 && rig.now == 0,
                    "failed rebuild must enter cooldown");
        }

        try (Rig rig = new Rig()) {
            rig.initResult = null;
            rig.engine.start();
            rig.await = () -> rig.now = 1999;
            Output timedOut = rig.request();
            check(!timedOut.success && rig.now == 2000, "init timed out at wrong time");
            rig.init.accept(true);
            check(!rig.request().success && rig.now == 2000 && rig.connects == 1,
                    "stale init or unexpected wait");
            rig.initResult = false;
            rig.now = 11_999;
            check(!rig.request().success && rig.connects == 1, "early retry");
            ++rig.now;
            check(!rig.request().success && !rig.request().success && rig.connects == 2,
                    "unusable retry budget");
            rig.initResult = true;
            rig.engine.packageChanged(true);
            check(rig.request().success && rig.now == 12_000 && rig.connects == 3,
                    "package change bypassed cooldown");
        }
    }

    private static void byteLimitAndDump() {
        try (Rig rig = new Rig()) {
            rig.engine.start();
            rig.submit = id -> {
                rig.events.begin(id, PCM);
                for (long i = 0; i < SpeechChunks.BYTE_LIMIT; i += 8192) {
                    rig.events.audio(id, new byte[8192]);
                }
                rig.events.finished(id, true);
            };
            Output output = rig.request();
            check(!output.success && output.terminal == 1 && rig.stops == 1, "byte limit");
            check(rig.counter("byteLimit") == 1 && rig.counter("maxChunkBytes") == 4_186_112,
                    "byte counters");
            check(!rig.request(SAMPLE, 100, true).success && rig.counter("nested") == 1,
                    "nested request counter");
        }
    }

    private static void voices(Path fixture) throws Exception {
        List<String> expected = Files.readAllLines(fixture).stream().filter(s -> !s.startsWith("#")).toList();
        List<String> actual = SpeechVoices.LOCALES.stream().map(Locale::toLanguageTag).sorted().toList();
        check(actual.equals(expected), "voice locale table");
        check(SpeechVoices.byName("en-US-x-espeak").equals(Locale.US), "name lookup");
        check(SpeechVoices.availability("eng", "USA", "") == 1, "country availability");
        check(SpeechVoices.availability("eng", "GBR", "scotland") == 2, "variant availability");
        check(SpeechVoices.match("zho", "HKG", "").equals(Locale.forLanguageTag("zh-HK")), "Cantonese");
        check(SpeechVoices.availability("xxx", "", "") == -2, "unknown language");
    }

    public static void main(String[] args) throws Exception {
        speechChunks();
        deadlineAndStaleId();
        lostAndCancelled();
        unavailable();
        byteLimitAndDump();
        voices(Path.of(args[0]));
        System.out.println("PASS speech engine: chunking, bounds, cancellation, rebuilds, voices and counters");
    }
}
