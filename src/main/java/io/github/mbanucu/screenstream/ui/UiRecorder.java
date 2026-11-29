package io.github.mbanucu.screenstream.ui;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.BlockingQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.LinkedBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.logging.Logger;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * Writes a UI run to the app's external files directory, one snapshot per file,
 * one index row per snapshot and one event per line.
 *
 * <pre>
 * &lt;files&gt;/ui/
 *   index.csv        n,device_ns,wall_ms,revision,trigger,bytes,format
 *   events.ndjson    the #33 event line, byte for byte
 *   actions.jsonl    one gesture instruction per line, four keys
 *   ui-00001.json    one file per snapshot, named by {@code n}
 *   latest.json      the newest snapshot, overwritten atomically
 * </pre>
 *
 * <p>The accessibility callback, the service worker and a control thread only
 * enqueue. One writer thread encodes, appends and renames, so no read or event
 * callback ever waits for the disk. Events are flushed one line at a time, which
 * is what lets a killed process leave a readable file with at most a partial
 * last line; snapshots and {@code latest} go through {@link UiFiles} so a reader
 * sees the old file or the complete new one, never half.
 *
 * <p>The byte ceiling counts the files in the directory, not the churn of
 * rewriting {@code latest}. When the next batch would cross it, the writer stops
 * itself, closes the append streams and records a one-line reason that
 * {@code ui_record}/{@code ui_status} report. The card is not filled and the
 * index never names a snapshot whose file was not written.
 *
 * <p>There is no Android type here: a test can drive this class with a temporary
 * directory.
 */
public final class UiRecorder {

    /** The default ceiling: a quarter of a gigabyte, a few minutes of a busy app. */
    public static final long DEFAULT_MAX_BYTES = 256L * 1024 * 1024;

    /** The index beside the snapshots. */
    public static final String INDEX = "index.csv";
    /** The event log beside the snapshots. */
    public static final String EVENTS = "events.ndjson";
    /** The instruction log of the gestures a run dispatched. */
    public static final String ACTIONS = "actions.jsonl";
    private static final String HEADER =
            "n,device_ns,wall_ms,revision,trigger,bytes,format\n";
    private static final Logger LOG =
            Logger.getLogger("io.github.mbanucu.screenstream.ui");
    private static final Pattern SNAPSHOT =
            Pattern.compile("ui-(\\d+)\\.(?:json|xml|txt)");
    private static final Pattern RECORD_FILE =
            Pattern.compile("(?:index\\.csv|events\\.ndjson|actions\\.jsonl"
                    + "|latest\\.(?:json|xml|txt)"
                    + "|ui-\\d+\\.(?:json|xml|txt)|\\.?.*\\.tmp)");

    /**
     * Guards the action file when no recorder owns it: the standalone append
     * and the writer's own append never open the same file at once.
     */
    private static final Object ACTIONS_LOCK = new Object();

    private static final Object ACTIVE = new Object();
    private static volatile UiRecorder active;
    private static volatile UiRecorder last;

    private final File directory;
    private final List<UiFormat> formats;
    private final long maxBytes;
    // Unbounded on purpose: the service caps reads at 10 Hz and the writer only
    // holds references, never encoded bytes. A disk that stops answering is a
    // ceiling/IO stop, not a queue this producer should block on.
    private final BlockingQueue<Command> queue = new LinkedBlockingQueue<>();
    private final Object queueLock = new Object();
    private final CountDownLatch done = new CountDownLatch(1);
    private final Object stateLock = new Object();

    private FileOutputStream indexOut;
    private FileOutputStream eventsOut;
    private FileOutputStream actionsOut;
    private Thread writer;
    private long nextN = 1;
    private volatile long lastN;
    private volatile long eventsWritten;
    private volatile long actionsWritten;
    private volatile long bytesUsed;
    private volatile long lastQueuedEventN;
    private volatile boolean stopping;
    private volatile boolean closed;
    private volatile String stopReason;

    private UiRecorder(File directory, List<UiFormat> formats, long maxBytes) {
        this.directory = directory;
        this.formats = Collections.unmodifiableList(new ArrayList<>(formats));
        this.maxBytes = maxBytes;
    }

    /**
     * Starts a recording, or returns the one already running.
     *
     * <p>A start without {@code truncate} while a recording runs changes nothing,
     * so two {@code ui_record} calls return the same run. With {@code truncate}
     * the old writer is stopped and the recording files are deleted, so the new
     * run starts at {@code n=1}.
     *
     * @param lastEventN the newest event already in the ring; older events are
     *                   history from before this run and are not written
     * @throws IOException when the directory or the append streams
     *                     cannot be opened
     */
    public static UiRecorder start(File directory, List<UiFormat> formats, long maxBytes,
            boolean truncate, long lastEventN) throws IOException {
        if (directory == null) {
            throw new IllegalArgumentException("no recording directory");
        }
        if (formats == null || formats.isEmpty()) {
            throw new IllegalArgumentException("no recording format");
        }
        if (maxBytes <= 0) {
            throw new IllegalArgumentException("max must be positive");
        }
        synchronized (ACTIVE) {
            if (active != null && active.recording() && !truncate) {
                return active;
            }
        }
        UiRecorder previous;
        synchronized (ACTIVE) {
            previous = active;
            active = null;
        }
        if (previous != null) {
            previous.stop("restarted", null, 5000);
        }
        UiRecorder recorder = new UiRecorder(directory, formats, maxBytes);
        recorder.begin(truncate, lastEventN);
        synchronized (ACTIVE) {
            last = recorder;
            if (recorder.recording()) {
                active = recorder;
            }
        }
        return recorder;
    }

    /** The recording that is writing, or null. */
    public static UiRecorder active() {
        return active;
    }

    /** The active recorder, or the last one that ran; what status reports. */
    public static UiRecorder current() {
        UiRecorder running = active;
        return running != null ? running : last;
    }

    /** Forgets the last run, after {@code ui_clear} deleted its directory. */
    static void forget() {
        synchronized (ACTIVE) {
            last = null;
        }
    }

    /** Stops the running recording and waits for its files to close. */
    public static boolean stopActive(String reason, UiEventRing ring) {
        UiRecorder running = active;
        if (running == null) {
            return false;
        }
        running.stop(reason, ring, 10_000);
        return true;
    }

    /** Enqueues one revision and the events it flushed; the service worker's call. */
    static void recordActive(UiSnapshot snapshot, UiTrigger trigger, UiEventRing ring) {
        UiRecorder running = active;
        if (running != null) {
            running.record(snapshot, trigger, ring);
        }
    }

    /**
     * Appends one instruction record to {@code <directory>/actions.jsonl}.
     *
     * <p>While a recording is open the active writer's thread does it, so a
     * gesture never waits for the disk. With no recording open there is no
     * writer to borrow; the caller is the control-provider thread, never the
     * accessibility callback, so a short append-and-flush there is safe and is
     * what keeps a sequence's actions on file even when nobody asked for a run.
     *
     * <p>A failure to write is swallowed on purpose: the control reply is the
     * authoritative result of the gesture, and a full card must not turn a tap
     * that landed into a reported failure.
     */
    static void recordAction(File directory, UiAction action) {
        if (action == null) {
            return;
        }
        UiRecorder running = active;
        if (running != null && running.enqueueAction(action)) {
            return;
        }
        appendAction(directory, action);
    }

    private boolean enqueueAction(UiAction action) {
        synchronized (queueLock) {
            if (stopping || closed) {
                return false;
            }
            queue.add(new ActionCommand(action));
            return true;
        }
    }

    /** The no-recording append; one open, one line, one flush, one close. */
    private static void appendAction(File directory, UiAction action) {
        if (directory == null) {
            return;
        }
        synchronized (ACTIONS_LOCK) {
            try {
                if (!directory.isDirectory() && !directory.mkdirs() && !directory.isDirectory()) {
                    return;
                }
                File file = new File(directory, ACTIONS);
                boolean fresh = file.length() == 0;
                try (FileOutputStream out = new FileOutputStream(file, true)) {
                    if (!fresh) {
                        startLine(out, file);
                    }
                    write(out, action.json() + "\n");
                }
            } catch (IOException ignored) {
                // See the method comment: the reply already says what happened.
            }
        }
    }

    /** Enqueues one revision with no event batch. */
    public void snapshot(UiSnapshot snapshot, UiTrigger trigger) {
        enqueue(snapshot, trigger, Collections.emptyList());
    }

    /**
     * Enqueues one revision and the events that became final with it.
     *
     * <p>The caller passes an explicit list when it already knows which events
     * belong to this revision, as the tests do. The service passes the ring
     * through {@link #record(UiSnapshot, UiTrigger, UiEventRing)}, which keeps the
     * cursor of what has already been written.
     */
    public void record(UiSnapshot snapshot, UiTrigger trigger, List<UiEvent> events) {
        enqueue(snapshot, trigger, events);
    }

    /** Enqueues one revision and the ring's new events, then advances the cursor. */
    public void record(UiSnapshot snapshot, UiTrigger trigger, UiEventRing ring) {
        synchronized (queueLock) {
            if (stopping || closed) {
                return;
            }
            queue.add(new SnapshotCommand(snapshot, trigger, System.currentTimeMillis(),
                    newEvents(ring)));
        }
    }

    /** Waits until every command enqueued before this call has been written. */
    public boolean awaitIdle() {
        CountDownLatch barrier = new CountDownLatch(1);
        synchronized (queueLock) {
            if (closed || stopping || writer == null) {
                return closed;
            }
            queue.add(new Barrier(barrier));
        }
        try {
            return barrier.await(10, TimeUnit.SECONDS);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            return false;
        }
    }

    /**
     * Stops the writer after the commands already queued, and waits for it.
     *
     * <p>Pending events are appended first, so an off/stop does not lose the
     * events that were already received. Calling it twice is safe.
     */
    public void stop(String reason, UiEventRing ring, long waitMs) {
        synchronized (queueLock) {
            if (!closed && !stopping) {
                stopping = true;
                if (ring != null) {
                    List<UiEvent> pending = newEvents(ring);
                    if (!pending.isEmpty()) {
                        queue.add(new EventsCommand(pending));
                    }
                }
                queue.add(new StopCommand(reason == null || reason.trim().isEmpty()
                        ? "stopped"
                        : reason.trim()));
            }
        }
        try {
            done.await(Math.max(1, waitMs), TimeUnit.MILLISECONDS);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        }
    }

    /** The directory this run writes into. */
    public File directory() {
        return directory;
    }

    /** The formats written for each revision. */
    public List<UiFormat> formats() {
        return formats;
    }

    /** {@code json}, {@code xml}, {@code text}, or {@code all} for several. */
    public String formatLabel() {
        return formats.size() == 1 ? UiEncoders.wire(formats.get(0)) : "all";
    }

    /** The configured ceiling in bytes. */
    public long maxBytes() {
        return maxBytes;
    }

    /** The number of the newest snapshot written, or 0 before the first. */
    public long lastN() {
        return lastN;
    }

    /** Event lines written. */
    public long eventsWritten() {
        return eventsWritten;
    }

    /** Action lines written. */
    public long actionsWritten() {
        return actionsWritten;
    }

    /** The bytes the recording directory held when it was last changed. */
    public long bytes() {
        return bytesUsed;
    }

    /** True while the writer accepts commands. */
    public boolean recording() {
        return !closed && !stopping;
    }

    /** The reason the writer closed, or null while it runs. */
    public String stopReason() {
        return stopReason;
    }

    //
    // --- setup -------------------------------------------------------------

    private void begin(boolean truncate, long lastEventN) throws IOException {
        if (!directory.isDirectory() && !directory.mkdirs() && !directory.isDirectory()) {
            throw new IOException("could not create directory " + directory);
        }
        if (truncate) {
            deleteRecordingFiles(directory);
        }
        bytesUsed = directoryBytes(directory);
        this.lastQueuedEventN = Math.max(0, lastEventN);
        if (bytesUsed >= maxBytes) {
            closed = true;
            stopReason = "ceiling";
            done.countDown();
            return;
        }
        nextN = truncate ? 1 : Math.max(lastIndexN(), maxSnapshotN()) + 1;

        File index = new File(directory, INDEX);
        boolean freshIndex = index.length() == 0;
        File events = new File(directory, EVENTS);
        File actions = new File(directory, ACTIONS);
        try {
            indexOut = new FileOutputStream(index, true);
            if (freshIndex) {
                bytesUsed += write(indexOut, HEADER);
            } else {
                bytesUsed += startLine(indexOut, index);
            }

            eventsOut = new FileOutputStream(events, true);
            if (events.length() > 0) {
                bytesUsed += startLine(eventsOut, events);
            }

            actionsOut = new FileOutputStream(actions, true);
            if (actions.length() > 0) {
                bytesUsed += startLine(actionsOut, actions);
            }
        } catch (IOException failed) {
            // A half-open set would keep the directory marked as recording with
            // no writer; close them and let the control reply say what failed.
            closeQuietly(indexOut);
            closeQuietly(eventsOut);
            closeQuietly(actionsOut);
            indexOut = null;
            eventsOut = null;
            actionsOut = null;
            throw failed;
        }

        writer = new Thread(this::run, "screenstream-ui-record");
        writer.setDaemon(true);
        writer.start();
        LOG.info("ui record started in " + directory + " (" + formatLabel()
                + ", " + maxBytes + " bytes)");
    }

    private static void deleteRecordingFiles(File directory) {
        File[] files = directory.listFiles();
        if (files == null) {
            return;
        }
        for (File file : files) {
            if (file.isFile() && RECORD_FILE.matcher(file.getName()).matches()) {
                // A failed truncate is not fatal: the new index still starts at 1
                // and the next write replaces a same-numbered file atomically.
                file.delete();
            }
        }
    }

    private static long directoryBytes(File directory) {
        long total = 0;
        File[] files = directory.listFiles();
        if (files == null) {
            return 0;
        }
        for (File file : files) {
            if (file.isDirectory()) {
                total += directoryBytes(file);
            } else {
                total += file.length();
            }
        }
        return total;
    }

    private long maxSnapshotN() {
        long highest = 0;
        File[] files = directory.listFiles();
        if (files == null) {
            return 0;
        }
        for (File file : files) {
            Matcher matcher = SNAPSHOT.matcher(file.getName());
            if (matcher.matches()) {
                try {
                    highest = Math.max(highest, Long.parseLong(matcher.group(1)));
                } catch (NumberFormatException ignored) {
                    // A number too large for a long is not one this writer made.
                }
            }
        }
        return highest;
    }

    private long lastIndexN() {
        File index = new File(directory, INDEX);
        if (!index.isFile()) {
            return 0;
        }
        long highest = 0;
        try (java.io.BufferedReader reader = new java.io.BufferedReader(
                new java.io.FileReader(index, StandardCharsets.UTF_8))) {
            String line;
            while ((line = reader.readLine()) != null) {
                int comma = line.indexOf(',');
                if (comma <= 0 || commas(line) < 6) {
                    // The header, or a partial last line after a killed process.
                    continue;
                }
                try {
                    highest = Math.max(highest, Long.parseLong(line.substring(0, comma)));
                } catch (NumberFormatException ignored) {
                    // Not a row this writer made; a reader skips it too.
                }
            }
        } catch (IOException ignored) {
            // A file that cannot be read is treated as no previous rows; the
            // filename scan below still keeps the new run from reusing an n.
        }
        return highest;
    }

    private static int commas(String line) {
        int count = 0;
        for (int i = 0; i < line.length(); i++) {
            if (line.charAt(i) == ',') {
                count++;
            }
        }
        return count;
    }

    /**
     * Makes sure an append starts on a fresh line.
     *
     * <p>A killed process can leave a partial last line. It is not repaired -
     * a parser tolerates it - but the next record must not be glued onto it.
     */
    private static long startLine(FileOutputStream out, File file) throws IOException {
        if (file.length() == 0) {
            return 0;
        }
        int last;
        try (RandomAccessFile reader = new RandomAccessFile(file, "r")) {
            reader.seek(file.length() - 1);
            last = reader.read();
        }
        if (last == '\n') {
            return 0;
        }
        return write(out, "\n");
    }

    private static long write(FileOutputStream out, String text) throws IOException {
        byte[] bytes = text.getBytes(StandardCharsets.UTF_8);
        out.write(bytes);
        out.flush();
        return bytes.length;
    }

    //
    // --- the writer thread -------------------------------------------------

    private void run() {
        try {
            while (!closed) {
                Command command = queue.take();
                if (command instanceof SnapshotCommand) {
                    writeSnapshot((SnapshotCommand) command);
                } else if (command instanceof EventsCommand) {
                    writeEvents((EventsCommand) command);
                } else if (command instanceof ActionCommand) {
                    writeAction((ActionCommand) command);
                } else if (command instanceof Barrier) {
                    ((Barrier) command).latch.countDown();
                } else if (command instanceof StopCommand) {
                    finish(((StopCommand) command).reason);
                }
            }
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            finish("interrupted");
        } catch (Throwable failed) {
            // Only the type is logged: a message can quote a path or a screen.
            finish("io: " + failed.getClass().getSimpleName());
        } finally {
            drainBarriers();
            synchronized (ACTIVE) {
                if (active == this) {
                    active = null;
                }
            }
            done.countDown();
        }
    }

    private void writeSnapshot(SnapshotCommand command) throws IOException {
        if (command.snapshot == null) {
            return;
        }
        long n = nextN;
        List<byte[]> payloads = new ArrayList<>(formats.size());
        for (UiFormat format : formats) {
            payloads.add(UiEncoders.encode(command.snapshot, format)
                    .getBytes(StandardCharsets.UTF_8));
        }

        long snapshotBytes = 0;
        long projected = 0;
        for (int i = 0; i < formats.size(); i++) {
            byte[] payload = payloads.get(i);
            snapshotBytes += payload.length;
            projected += payload.length;
            // latest is replaced, not appended: only the size change is new.
            projected += payload.length - latest(formats.get(i)).length();
        }
        String row = n + "," + command.snapshot.device_ns + "," + command.wall_ms + ","
                + command.snapshot.revision + "," + command.trigger.wire() + ","
                + snapshotBytes + "," + formatLabel() + "\n";
        byte[] rowBytes = row.getBytes(StandardCharsets.UTF_8);
        projected += rowBytes.length;
        List<byte[]> eventLines = new ArrayList<>(command.events.size());
        for (UiEvent event : command.events) {
            byte[] line = (event.json() + "\n").getBytes(StandardCharsets.UTF_8);
            eventLines.add(line);
            projected += line.length;
        }
        if (bytesUsed + projected > maxBytes) {
            finish("ceiling");
            return;
        }

        for (int i = 0; i < formats.size(); i++) {
            UiFormat format = formats.get(i);
            byte[] payload = payloads.get(i);
            File target = new File(directory, name(n, format));
            long size = UiFiles.write(target, out -> out.write(payload));
            File latest = latest(format);
            long oldSize = latest.length();
            UiFiles.write(latest, out -> out.write(payload));
            bytesUsed += size + (payload.length - oldSize);
        }
        indexOut.write(rowBytes);
        indexOut.flush();
        bytesUsed += rowBytes.length;
        lastN = n;
        nextN = n + 1;

        writeEventLines(eventLines);
    }

    private void writeEvents(EventsCommand command) throws IOException {
        List<byte[]> lines = new ArrayList<>(command.events.size());
        for (UiEvent event : command.events) {
            lines.add((event.json() + "\n").getBytes(StandardCharsets.UTF_8));
        }
        writeEventLines(lines);
    }

    private void writeEventLines(List<byte[]> lines) throws IOException {
        for (byte[] line : lines) {
            if (bytesUsed + line.length > maxBytes) {
                finish("ceiling");
                return;
            }
            eventsOut.write(line);
            // A line at a time: a killed process loses at most this one.
            eventsOut.flush();
            bytesUsed += line.length;
            eventsWritten++;
        }
    }

    /**
     * One action line, flushed at once. The log is small and a caller reads it
     * right after a sequence, so a buffered tail would be a missing instruction.
     */
    private void writeAction(ActionCommand command) throws IOException {
        byte[] line = (command.action.json() + "\n").getBytes(StandardCharsets.UTF_8);
        synchronized (ACTIONS_LOCK) {
            if (actionsOut == null) {
                return;
            }
            if (bytesUsed + line.length > maxBytes) {
                finish("ceiling");
                return;
            }
            actionsOut.write(line);
            actionsOut.flush();
            bytesUsed += line.length;
            actionsWritten++;
        }
    }

    private File latest(UiFormat format) {
        return new File(directory, "latest." + UiEncoders.extension(format));
    }

    private static String name(long n, UiFormat format) {
        return String.format(Locale.US, "ui-%05d.%s", n,
                UiEncoders.extension(format));
    }

    private void finish(String reason) {
        synchronized (stateLock) {
            if (stopReason == null) {
                stopReason = reason;
            }
            if (closed) {
                return;
            }
            closed = true;
            closeQuietly(indexOut);
            closeQuietly(eventsOut);
            closeQuietly(actionsOut);
            indexOut = null;
            eventsOut = null;
            actionsOut = null;
        }
        LOG.info("ui record stopped: " + stopReason);
    }

    private static void closeQuietly(FileOutputStream out) {
        if (out == null) {
            return;
        }
        try {
            out.flush();
            out.close();
        } catch (IOException ignored) {
            // Nothing left to do with a stream that refuses to close.
        }
    }

    private void drainBarriers() {
        Command command;
        while ((command = queue.poll()) != null) {
            if (command instanceof Barrier) {
                ((Barrier) command).latch.countDown();
            }
        }
    }

    private List<UiEvent> newEvents(UiEventRing ring) {
        if (ring == null) {
            return Collections.emptyList();
        }
        List<UiEvent> all = ring.recent(UiEventRing.CAPACITY, false, 0);
        List<UiEvent> fresh = new ArrayList<>();
        for (UiEvent event : all) {
            if (event.n > lastQueuedEventN) {
                fresh.add(event);
                lastQueuedEventN = event.n;
            }
        }
        return fresh;
    }

    private void enqueue(UiSnapshot snapshot, UiTrigger trigger, List<UiEvent> events) {
        if (snapshot == null) {
            return;
        }
        synchronized (queueLock) {
            if (stopping || closed) {
                return;
            }
            List<UiEvent> copy = events == null || events.isEmpty()
                    ? Collections.emptyList()
                    : Collections.unmodifiableList(new ArrayList<>(events));
            queue.add(new SnapshotCommand(snapshot, trigger == null ? UiTrigger.CHANGE : trigger,
                    System.currentTimeMillis(), copy));
        }
    }

    //
    // --- commands ----------------------------------------------------------

    private interface Command {
    }

    private static final class SnapshotCommand implements Command {
        final UiSnapshot snapshot;
        final UiTrigger trigger;
        final long wall_ms;
        final List<UiEvent> events;

        SnapshotCommand(UiSnapshot snapshot, UiTrigger trigger, long wall_ms,
                List<UiEvent> events) {
            this.snapshot = snapshot;
            this.trigger = trigger;
            this.wall_ms = wall_ms;
            this.events = events;
        }
    }

    private static final class EventsCommand implements Command {
        final List<UiEvent> events;

        EventsCommand(List<UiEvent> events) {
            this.events = events;
        }
    }

    private static final class ActionCommand implements Command {
        final UiAction action;

        ActionCommand(UiAction action) {
            this.action = action;
        }
    }

    private static final class Barrier implements Command {
        final CountDownLatch latch;

        Barrier(CountDownLatch latch) {
            this.latch = latch;
        }
    }

    private static final class StopCommand implements Command {
        final String reason;

        StopCommand(String reason) {
            this.reason = reason;
        }
    }
}
