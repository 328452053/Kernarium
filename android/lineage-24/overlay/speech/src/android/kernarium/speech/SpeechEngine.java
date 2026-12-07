// SPDX-License-Identifier: Apache-2.0
package android.kernarium.speech;

import java.io.PrintWriter;
import java.util.ArrayDeque;
import java.util.Locale;
import java.util.concurrent.Executor;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.ScheduledFuture;
import java.util.concurrent.TimeUnit;
import java.util.function.BooleanSupplier;
import java.util.function.Consumer;

final class SpeechEngine {
    record Format(int sampleRate, int encoding, int channels) {}
    record Request(CharSequence text, Locale locale, int rate, int pitch, boolean nested) {}

    interface Clock {
        long millis();
        // Called with the engine monitor held. A fake may advance time instead of waiting.
        void await(Object monitor, long millis) throws InterruptedException;
    }

    interface ClientFactory {
        Client connect(Consumer<Boolean> initialized, Events events);
    }

    interface Client {
        boolean submit(CharSequence text, Locale locale, int rate, int pitch, String id,
                BooleanSupplier submitted);
        boolean stop();
        void shutdown();
        // Read by the client worker, for the identity counters.
        String engine();
    }

    interface Events {
        void begin(String id, Format format);
        void audio(String id, byte[] pcm);
        void finished(String id, boolean success);
    }

    interface Output {
        boolean start(Format format);
        boolean audio(byte[] pcm, BooleanSupplier cancelled);
        void finished(boolean success);
    }

    static final String ESPEAK = "com.reecedunn.espeak";
    private static final long INIT_MILLIS = 2000;
    private static final long RETRY_MILLIS = 10_000;

    private enum Connection { CONNECTING, READY, SUSPECT, UNUSABLE, CLOSED }
    private enum End { SUCCESS, INNER_ERROR, PACKAGE_CHANGE, DEADLINE, CLIENT_REPORT, LIMIT, CANCEL }

    private final ClientFactory factory;
    private final Executor worker;
    private final ScheduledExecutorService timers;
    private final Clock clock;

    // The worker owns the framework client and is the only thread that calls it.
    // Never hold this monitor over Binder, an output callback, or shutdown.
    private Client client;
    private Connection connection = Connection.SUSPECT;
    private long generation;
    private long initDeadline;
    private ScheduledFuture<?> initTimer;
    private long retryAt;
    private boolean packageEnabled = true;
    private Run run;
    private long requests;
    private long nested;
    private long completed;
    private long failed;
    private long cancelled;
    private long chunks;
    private long maxChunkBytes;
    private long lastDeadlineMillis;
    private long lastSubmissionMillis;
    private long rebuilds;
    private long nextId;
    private int engineIdentity; // 0 none, 1 eSpeak NG, 2 any other package
    private final long[] endings = new long[End.values().length];

    private static final class Run {
        boolean cancelled;
        Chunk chunk;
    }

    private static final class Chunk {
        final String id;
        final long generation;
        final ArrayDeque<byte[]> pcm = new ArrayDeque<>();
        long deadline;
        long bytes;
        Format format;
        boolean queued;
        End end;
        ScheduledFuture<?> timer;

        Chunk(String id, long generation, long deadline) {
            this.id = id;
            this.generation = generation;
            this.deadline = deadline;
        }
    }

    SpeechEngine(ClientFactory factory, Executor worker, ScheduledExecutorService timers,
            Clock clock) {
        this.factory = factory;
        this.worker = worker;
        this.timers = timers;
        this.clock = clock;
    }

    synchronized void start() {
        connect();
    }

    synchronized void packageChanged(boolean enabled) {
        if (connection == Connection.CLOSED) {
            return;
        }
        packageEnabled = enabled;
        if (!enabled) {
            if (run != null && run.chunk != null && end(run.chunk, End.PACKAGE_CHANGE)) {
                stopInner(run.chunk.generation, false);
            }
            cancelInitTimer();
            ++generation;
            connection = Connection.UNUSABLE;
            engineIdentity = 0;
            worker.execute(this::disconnect);
            notifyAll();
        } else if (connection != Connection.CONNECTING && connection != Connection.READY) {
            connect();
        }
    }

    private void connect() {
        cancelInitTimer();
        long epoch = ++generation;
        if (epoch > 1) {
            ++rebuilds;
        }
        initDeadline = clock.millis() + INIT_MILLIS;
        connection = Connection.CONNECTING;
        initTimer = timers.schedule(() -> initialized(epoch, false), INIT_MILLIS, TimeUnit.MILLISECONDS);
        worker.execute(() -> open(epoch));
        notifyAll();
    }

    private void cancelInitTimer() {
        if (initTimer != null) {
            initTimer.cancel(false);
            initTimer = null;
        }
    }

    private void open(long epoch) {
        synchronized (this) {
            if (epoch != generation || connection != Connection.CONNECTING) {
                return;
            }
        }
        try {
            disconnect();
            client = factory.connect(success -> initialized(epoch, success), new ClientEvents());
            updateIdentity(epoch);
        } catch (RuntimeException ignored) {
            initialized(epoch, false);
        }
    }

    private void disconnect() {
        Client previous = client;
        client = null;
        if (previous != null) {
            previous.shutdown();
        }
    }

    private void updateIdentity(long epoch) {
        String name = client == null ? null : client.engine();
        synchronized (this) {
            if (generation == epoch) {
                engineIdentity = name == null ? 0 : ESPEAK.equals(name) ? 1 : 2;
            }
        }
    }

    private synchronized void initialized(long epoch, boolean success) {
        if (generation != epoch || connection != Connection.CONNECTING) {
            return;
        }
        cancelInitTimer();
        long now = clock.millis();
        if (success && now < initDeadline) {
            connection = Connection.READY;
        } else if (epoch == 1 && now < initDeadline) {
            connection = Connection.SUSPECT;
        } else {
            connection = Connection.UNUSABLE;
            retryAt = now + RETRY_MILLIS;
        }
        notifyAll();
    }

    private boolean ready(Run active) throws InterruptedException {
        synchronized (this) {
            if (packageEnabled && (connection == Connection.SUSPECT
                    || (connection == Connection.UNUSABLE && clock.millis() >= retryAt))) {
                connect();
            }
            while (!active.cancelled && connection == Connection.CONNECTING) {
                long remaining = initDeadline - clock.millis();
                if (remaining <= 0) {
                    initialized(generation, false);
                    break;
                }
                clock.await(this, remaining);
            }
            return !active.cancelled && connection == Connection.READY;
        }
    }

    void synthesize(Request request, Output output) {
        Run active = new Run();
        synchronized (this) {
            ++requests;
            if (request.nested()) {
                ++nested;
            }
            run = active;
        }
        boolean success = false;
        try {
            if (!request.nested() && ready(active)) {
                success = render(active, request, output);
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } finally {
            finish(active, output, success);
        }
    }

    private void finish(Run active, Output output, boolean success) {
        synchronized (this) {
            if (active.chunk != null && end(active.chunk, End.CANCEL)) {
                stopInner(active.chunk.generation, true);
            }
            run = null;
            if (active.cancelled) {
                ++cancelled;
                return; // The framework has already dispatched the stop.
            }
            if (success) {
                ++completed;
            } else {
                ++failed;
            }
        }
        output.finished(success);
    }

    private boolean render(Run active, Request request, Output output) throws InterruptedException {
        SpeechChunks text = new SpeechChunks(request.text(), request.locale(), request.rate());
        Format format = null;
        Chunk chunk = submit(active, request, text.hasNext() ? text.next() : request.text());
        while (chunk != null) {
            Chunk next = null;
            while (true) {
                byte[] pcm;
                Format reported;
                synchronized (this) {
                    while (!active.cancelled && chunk.end == null && chunk.pcm.isEmpty()
                            && (format != null || chunk.format == null)) {
                        long remaining = chunk.deadline - clock.millis();
                        if (remaining <= 0) {
                            expire(chunk);
                        } else {
                            clock.await(this, remaining);
                        }
                    }
                    if (active.cancelled || (chunk.end != null && chunk.end != End.SUCCESS)) {
                        return false;
                    }
                    if (chunk.end == End.SUCCESS && next == null && text.hasNext()) {
                        // Pipeline one chunk ahead while delivering the previous chunk's tail.
                        next = submit(active, request, text.next());
                        if (next == null) {
                            return false;
                        }
                    }
                    pcm = chunk.pcm.poll();
                    reported = chunk.format;
                    if (pcm == null && chunk.end == End.SUCCESS) {
                        if (reported == null) {
                            return false;
                        }
                        break;
                    }
                }
                if (reported == null || (format != null && !format.equals(reported))) {
                    return false;
                }
                if (format == null) {
                    format = reported;
                    if (isCancelled(active) || !output.start(format)) {
                        return false;
                    }
                }
                if (pcm != null && (isCancelled(active) || !output.audio(pcm, () -> isCancelled(active)))) {
                    return false;
                }
            }
            if (format == null) {
                format = chunk.format;
                if (isCancelled(active) || !output.start(format)) {
                    return false;
                }
            } else if (!format.equals(chunk.format)) {
                return false;
            }
            chunk = next;
        }
        return format != null;
    }

    private synchronized boolean isCancelled(Run active) {
        return active.cancelled;
    }

    private synchronized Chunk submit(Run active, Request request, CharSequence text) {
        if (active.cancelled || connection != Connection.READY) {
            return null;
        }
        long bound = SpeechChunks.deadlineMillis(text.length(), request.rate());
        Chunk chunk = new Chunk(Long.toString(++nextId), generation, clock.millis() + bound);
        active.chunk = chunk;
        ++chunks;
        lastDeadlineMillis = bound;
        lastSubmissionMillis = clock.millis();
        // An output callback may block on Android playback. The timer still stops the job.
        chunk.timer = timers.schedule(() -> expire(chunk), bound, TimeUnit.MILLISECONDS);
        worker.execute(() -> send(chunk, request, text, bound));
        return chunk;
    }

    private void send(Chunk chunk, Request request, CharSequence text, long bound) {
        synchronized (this) {
            if (chunk.end != null || connection != Connection.READY || generation != chunk.generation) {
                return;
            }
        }
        boolean accepted = false;
        try {
            accepted = client != null && client.submit(text, request.locale(), request.rate(),
                    request.pitch(), chunk.id, () -> submitted(chunk, bound));
        } catch (RuntimeException ignored) {
            // Binder setup can fail while the package is being replaced.
        }
        updateIdentity(chunk.generation);
        synchronized (this) {
            if (accepted) {
                chunk.queued = true;
            } else {
                end(chunk, End.INNER_ERROR);
            }
        }
    }

    private synchronized boolean submitted(Chunk chunk, long bound) {
        if (chunk.end != null) {
            return false;
        }
        lastSubmissionMillis = clock.millis();
        chunk.deadline = lastSubmissionMillis + bound;
        return true;
    }

    private synchronized void expire(Chunk chunk) {
        if (chunk.end != null) {
            return;
        }
        long remaining = chunk.deadline - clock.millis();
        if (remaining > 0) {
            chunk.timer = timers.schedule(() -> expire(chunk), remaining, TimeUnit.MILLISECONDS);
        } else if (end(chunk, End.DEADLINE)) {
            stopInner(chunk.generation, false);
        }
    }

    private boolean end(Chunk chunk, End reason) {
        if (chunk.end != null) {
            return false;
        }
        chunk.end = reason;
        chunk.timer.cancel(false);
        ++endings[reason.ordinal()];
        if (reason != End.SUCCESS) {
            chunk.pcm.clear();
        }
        if ((reason == End.INNER_ERROR || reason == End.DEADLINE || reason == End.CLIENT_REPORT)
                && connection == Connection.READY && generation == chunk.generation) {
            connection = Connection.SUSPECT;
        }
        notifyAll();
        return true;
    }

    private void stopInner(long epoch, boolean observeError) {
        worker.execute(() -> {
            boolean stopped = false;
            try {
                stopped = client != null && client.stop();
            } catch (RuntimeException ignored) {
                // The client may already have disconnected.
            }
            synchronized (this) {
                if (!stopped && observeError && generation == epoch && connection == Connection.READY) {
                    ++endings[End.INNER_ERROR.ordinal()];
                    connection = Connection.SUSPECT;
                }
            }
        });
    }

    synchronized void stop() {
        if (run != null && !run.cancelled) {
            run.cancelled = true;
            if (run.chunk != null && end(run.chunk, End.CANCEL)) {
                stopInner(run.chunk.generation, true);
            }
            notifyAll();
        }
    }

    synchronized void close() {
        stop();
        cancelInitTimer();
        connection = Connection.CLOSED;
        ++generation;
        worker.execute(this::disconnect);
    }

    private final class ClientEvents implements Events {
        private Chunk current(String id) {
            Chunk chunk = run == null ? null : run.chunk;
            return chunk != null && chunk.end == null && chunk.id.equals(id) ? chunk : null;
        }

        @Override
        public void begin(String id, Format format) {
            synchronized (SpeechEngine.this) {
                Chunk chunk = current(id);
                if (chunk != null) {
                    chunk.format = format;
                    SpeechEngine.this.notifyAll();
                }
            }
        }

        @Override
        public void audio(String id, byte[] pcm) {
            synchronized (SpeechEngine.this) {
                Chunk chunk = current(id);
                if (chunk == null || pcm.length == 0) {
                    return;
                }
                if (pcm.length >= SpeechChunks.BYTE_LIMIT - chunk.bytes) {
                    end(chunk, End.LIMIT);
                    stopInner(chunk.generation, true);
                    return;
                }
                chunk.bytes += pcm.length;
                maxChunkBytes = Math.max(maxChunkBytes, chunk.bytes);
                chunk.pcm.add(pcm);
                SpeechEngine.this.notifyAll();
            }
        }

        @Override
        public void finished(String id, boolean success) {
            synchronized (SpeechEngine.this) {
                Chunk chunk = current(id);
                if (chunk != null) {
                    end(chunk, success ? End.SUCCESS : End.CLIENT_REPORT);
                }
            }
        }
    }

    synchronized void dump(PrintWriter writer) {
        writer.printf("requests=%d nested=%d completed=%d failed=%d cancelled=%d chunks=%d%n",
                requests, nested, completed, failed, cancelled, chunks);
        writer.printf("pending=%d maxChunkBytes=%d lastDeadlineMillis=%d lastSubmissionMillis=%d%n",
                run != null && run.chunk != null && run.chunk.queued && run.chunk.end == null ? 1 : 0,
                maxChunkBytes, lastDeadlineMillis, lastSubmissionMillis);
        writer.printf("rebuilds=%d engineIdentity=%d innerError=%d packageChange=%d deadline=%d "
                        + "clientReport=%d byteLimit=%d%n",
                rebuilds, engineIdentity, endings[End.INNER_ERROR.ordinal()],
                endings[End.PACKAGE_CHANGE.ordinal()], endings[End.DEADLINE.ordinal()],
                endings[End.CLIENT_REPORT.ordinal()], endings[End.LIMIT.ordinal()]);
    }
}
