package io.github.mbanucu.screenstream.ui;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.concurrent.atomic.AtomicBoolean;

import io.github.mbanucu.control.Args;
import io.github.mbanucu.control.Reply;

/**
 * The one-shot UI methods and the live stream, as plain Java over a
 * {@link Source}.
 *
 * <p>{@code ui} reads one snapshot, encodes it, writes it atomically and replies
 * with the path; {@code ui_events} serves the bounded event ring; {@code
 * ui_status} is the cheap poll; {@code ui_start} and {@code ui_stop} own the
 * loopback stream; {@code ui_tap}, {@code ui_swipe} and {@code ui_sequence}
 * drive the phone through the same accessibility grant. The Android provider
 * only supplies the directories and the live {@link Source}, which is what lets
 * the tests here run on the build machine with no phone.
 *
 * <p>The payload is never in the reply: the {@code key=value} grammar is one
 * line per field, so multi-line XML cannot survive it. A path is also what
 * {@code adb pull} and the harness already consume.
 */
public final class UiMethods {

    /** The live state the provider reads; a test supplies a fake. */
    public interface Source {
        boolean available();

        UiSnapshot snapshot(String scope);

        UiSnapshot current();

        int eventCount();

        List<UiEvent> events(int limit, boolean since, long revision);

        /**
         * The live ring the stream replays history from; null when this source
         * has none (a fake used only for the one-shot methods).
         */
        default UiEventRing ring() {
            return null;
        }

        /**
         * A read with a trigger for the recording's {@code index.csv}; a fake
         * that does not record can leave the default and only implement
         * {@link #snapshot(String)}.
         */
        default UiSnapshot snapshot(String scope, UiTrigger trigger) {
            return snapshot(scope);
        }

        /**
         * The gesture driver, or null when this source cannot dispatch.
         *
         * <p>The Android source returns {@link UI#gestures()}; a fake used for
         * the read side leaves the default, so a gesture call is refused with a
         * sentence rather than a {@code NullPointerException}.
         */
        default UiSequenceRunner.Driver gestures() {
            return null;
        }
    }

    /**
     * Only one sequence runs at a time. Two gestures never overlap anyway - the
     * gate in the driver serialises them - but two scripts interleaving would
     * make each step's preconditions a race, so the second call is refused
     * rather than queued behind a script whose length it cannot know.
     */
    private static final AtomicBoolean SEQUENCING = new AtomicBoolean();

    /** A path outside the app's own directories; the caller turns it into 400. */
    private static final class Refused extends Exception {
        Refused(String message) {
            super(message);
        }
    }

    private final Source source;
    private final File defaultRoot;
    private final List<File> roots;

    public UiMethods(Source source, File defaultRoot, File... allowedRoots) {
        if (source == null) {
            throw new IllegalArgumentException("no source");
        }
        if (defaultRoot == null) {
            throw new IllegalArgumentException("no default directory");
        }
        this.source = source;
        this.defaultRoot = defaultRoot;
        List<File> all = new ArrayList<>();
        all.add(defaultRoot);
        if (allowedRoots != null) {
            for (File root : allowedRoots) {
                if (root != null) {
                    all.add(root);
                }
            }
        }
        this.roots = Collections.unmodifiableList(all);
    }

    /** One of {@code ui}, {@code ui_events}, {@code ui_status}, {@code ui_start},
     * {@code ui_stop}, {@code ui_record}, {@code ui_clear}, {@code ui_marker},
     * {@code ui_tap}, {@code ui_swipe} or {@code ui_sequence}, or null. */
    public Reply handle(String method, Args extras) {
        switch (method) {
            case "ui":
                return ui(extras);
            case "ui_events":
                return uiEvents(extras);
            case "ui_status":
                return status();
            case "ui_start":
                return start(extras);
            case "ui_stop":
                return stop();
            case "ui_record":
                return record(extras);
            case "ui_clear":
                return clear();
            case "ui_marker":
                return marker();
            case "ui_tap":
                return tap(extras);
            case "ui_swipe":
                return swipe(extras);
            case "ui_sequence":
                return sequence(extras);
            default:
                return null;
        }
    }

    private Reply ui(Args extras) {
        String requested = extras.string("format");
        UiFormat format;
        if (requested == null || requested.trim().isEmpty()) {
            format = UiFormat.XML;
        } else {
            format = UiFormat.of(requested);
            if (format == null) {
                return Reply.keyValue(400, "error",
                        "unknown format " + Reply.oneLine(requested)
                                + "; use xml, json or text");
            }
        }

        String scope = extras.string("scope");
        if (scope == null || scope.trim().isEmpty()) {
            scope = "app";
        } else {
            scope = scope.trim().toLowerCase(Locale.US);
            if (!"app".equals(scope) && !"all".equals(scope)) {
                return Reply.keyValue(400, "error",
                        "scope must be app or all, not " + Reply.oneLine(scope));
            }
        }

        if (!source.available()) {
            // Never enable anything: the system's accessibility settings are the
            // only place this can be turned on, and a control call is not that.
            return Reply.keyValue(400, "state", "failed", "why", "accessibility off");
        }

        UiSnapshot snapshot = source.snapshot(scope, UiTrigger.REQUEST);
        if (snapshot == null) {
            return Reply.keyValue(400, "state", "failed", "why", "no readable window");
        }

        File target;
        try {
            target = target(extras.string("to"), format);
        } catch (Refused refused) {
            return Reply.keyValue(400, "error", "refused: " + refused.getMessage());
        } catch (IOException failed) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "could not resolve the path: " + Reply.oneLine(failed.getMessage()));
        }

        byte[] bytes = UiEncoders.encode(snapshot, format).getBytes(StandardCharsets.UTF_8);
        try {
            UiFiles.write(target, out -> out.write(bytes));
        } catch (IOException failed) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "could not write " + target + ": "
                            + Reply.oneLine(failed.getMessage()));
        }

        return Reply.keyValue(0,
                "state", "ok",
                "format", UiEncoders.wire(format),
                "device_ns", snapshot.device_ns,
                "revision", snapshot.revision,
                "bytes", target.length(),
                "path", target.getAbsolutePath());
    }

    private Reply uiEvents(Args extras) {
        int limit = extras.intValue("n", 32);
        if (limit < 0 || limit > UiEventRing.CAPACITY) {
            return Reply.keyValue(400, "error",
                    "n must be 0.." + UiEventRing.CAPACITY + ", not " + limit);
        }
        boolean hasSince = extras.has("since");
        long since = extras.longValue("since", 0);
        List<UiEvent> events = source.events(limit, hasSince, since);
        StringBuilder body = new StringBuilder();
        for (UiEvent event : events) {
            if (body.length() > 0) {
                body.append('\n');
            }
            body.append("event=").append(Reply.oneLine(event.json()));
        }
        return Reply.of(0, body.toString());
    }

    private Reply status() {
        return Reply.of(0, statusBody());
    }

    /**
     * Starts the loopback stream, or reports the one already running.
     *
     * <p>Idempotent by construction: {@link UiServer#start} returns the running
     * server rather than binding a second port. A start while the accessibility
     * service is off is refused and changes nothing; this method never enables it.
     */
    private Reply start(Args extras) {
        if (!source.available()) {
            return Reply.keyValue(400, "state", "failed", "why", "accessibility off");
        }
        int port = extras.intValue("port", UiServer.PORT);
        if (port < 0 || port > 65535) {
            return Reply.keyValue(400, "error",
                    "port must be 0 (ephemeral) or 1..65535, not " + port);
        }
        List<UiFormat> formats;
        try {
            formats = formats(extras.string("formats"));
        } catch (IllegalArgumentException refused) {
            return Reply.keyValue(400, "error", refused.getMessage());
        }
        int history = extras.intValue("history", 0);
        if (history < 0 || history > UiEventRing.CAPACITY) {
            return Reply.keyValue(400, "error",
                    "history must be 0.." + UiEventRing.CAPACITY + ", not " + history);
        }
        boolean record = extras.booleanValue("record", false);
        List<UiFormat> recordFormats = null;
        long recordMax = UiRecorder.DEFAULT_MAX_BYTES;
        boolean recordTruncate = false;
        if (record) {
            try {
                recordFormats = recordFormats(extras.string("record_format"));
            } catch (IllegalArgumentException refused) {
                return Reply.keyValue(400, "error", refused.getMessage());
            }
            recordMax = extras.longValue("record_max", UiRecorder.DEFAULT_MAX_BYTES);
            if (recordMax <= 0) {
                return Reply.keyValue(400, "error",
                        "record_max must be positive, not " + recordMax);
            }
            recordTruncate = extras.booleanValue("record_truncate", false);
        }
        UiEventRing ring = source.ring();
        if (ring == null) {
            return Reply.keyValue(400, "state", "failed", "why", "no event ring");
        }
        boolean serving = UiServer.active() != null;
        try {
            UiServer.start(port, extras.booleanValue("events", true), formats, history,
                    source::current, ring);
        } catch (IOException failed) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "could not listen on 127.0.0.1:" + port + ": "
                            + Reply.oneLine(failed.getMessage()));
        }
        if (record) {
            Reply recording = beginRecording(recordFormats, recordMax, recordTruncate);
            if (recording.code != 0) {
                // A refused recording must not leave the stream this call just
                // opened behind; a stream that was already serving stays up.
                if (!serving) {
                    UiServer.stop();
                }
                return recording;
            }
        }
        return Reply.of(0, "state=ok\n" + statusBody());
    }

    /** Stops the stream and any UI recording; safe to call when both are stopped. */
    private Reply stop() {
        if (!source.available()) {
            return Reply.keyValue(400, "state", "failed", "why", "accessibility off");
        }
        UiServer.stop();
        UiRecorder.stopActive("stopped", source.ring());
        return Reply.of(0, "state=ok\n" + statusBody());
    }

    /**
     * The status body shared by {@code ui_status}, {@code ui_start} and
     * {@code ui_stop}.
     *
     * <p>The first five keys are the ones #35 shipped; {@code ui_port},
     * {@code ui_clients} and {@code ui_dropped} are additive, so a reader that
     * predates the socket still works. {@code clients} keeps its old position and
     * now means the live stream's subscribers, which is what its docs promised.
     */
    private String statusBody() {
        boolean on = source.available();
        UiSnapshot current = on ? source.current() : null;
        int port = UiServer.activePort();
        int clients = UiServer.activeClients();
        long dropped = UiServer.activeDropped();
        StringBuilder out = new StringBuilder();
        out.append("ui=").append(on ? "on" : "off").append('\n');
        out.append("revision=").append(current == null ? 0 : current.revision).append('\n');
        out.append("snapshot_ns=").append(current == null ? 0 : current.device_ns).append('\n');
        out.append("events=").append(source.eventCount()).append('\n');
        out.append("clients=").append(clients).append('\n');
        out.append("ui_port=").append(port < 0 ? "-" : String.valueOf(port)).append('\n');
        out.append("ui_clients=").append(clients).append('\n');
        out.append("ui_dropped=").append(dropped).append('\n');
        UiRecorder recorder = UiRecorder.current();
        boolean recording = recorder != null && recorder.recording();
        out.append("record=").append(recording ? "on" : "off").append('\n');
        out.append("record_path=").append(recorder == null
                ? "-" : recorder.directory().getAbsolutePath()).append('\n');
        out.append("record_format=").append(recorder == null
                ? "-" : recorder.formatLabel()).append('\n');
        out.append("record_n=").append(recorder == null ? 0 : recorder.lastN()).append('\n');
        out.append("record_bytes=").append(recorder == null ? 0 : recorder.bytes()).append('\n');
        out.append("record_max=").append(recorder == null
                ? UiRecorder.DEFAULT_MAX_BYTES : recorder.maxBytes()).append('\n');
        String why = "-";
        if (recording) {
            why = "-";
        } else if (recorder != null && recorder.stopReason() != null) {
            why = recorder.stopReason();
        }
        out.append("record_why=").append(Reply.oneLine(why)).append('\n');
        out.setLength(out.length() - 1);
        return out.toString();
    }

    /**
     * Starts writing into {@code <files>/ui}, or reports the run already open.
     *
     * <p>The current revision is copied first with trigger {@code start}, so a
     * pull immediately after {@code ui_record} has one row even on a quiet
     * screen. The writer closes itself at the ceiling and says why; this method
     * only reports that reason.
     */
    private Reply record(Args extras) {
        if (extras.booleanValue("off", false)) {
            UiRecorder.stopActive("stopped", source.ring());
            return Reply.of(0, "state=ok\n" + statusBody());
        }
        if (!source.available()) {
            return Reply.keyValue(400, "state", "failed", "why", "accessibility off");
        }
        List<UiFormat> formats;
        try {
            formats = recordFormats(extras.string("format"));
        } catch (IllegalArgumentException refused) {
            return Reply.keyValue(400, "error", refused.getMessage());
        }
        long max = extras.longValue("max", UiRecorder.DEFAULT_MAX_BYTES);
        if (max <= 0) {
            return Reply.keyValue(400, "error", "max must be positive, not " + max);
        }
        Reply started = beginRecording(formats, max, extras.booleanValue("truncate", false));
        if (started.code != 0) {
            return started;
        }
        return Reply.of(0, "state=ok\n" + statusBody());
    }

    /** The common start used by {@code ui_record} and {@code ui_start record:b:true}. */
    private Reply beginRecording(List<UiFormat> formats, long max, boolean truncate) {
        UiEventRing ring = source.ring();
        long newestEvent = 0;
        if (ring != null) {
            UiEvent newest = ring.newest();
            newestEvent = newest == null ? 0 : newest.n;
        }
        File directory = new File(defaultRoot, "ui");
        UiRecorder already = UiRecorder.active();
        UiRecorder recorder;
        try {
            recorder = UiRecorder.start(directory, formats, max, truncate, newestEvent);
        } catch (IOException failed) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "could not record in " + directory + ": "
                            + Reply.oneLine(failed.getMessage()));
        } catch (IllegalArgumentException refused) {
            return Reply.keyValue(400, "error", Reply.oneLine(refused.getMessage()));
        }
        if (!recorder.recording()) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "recording stopped: " + Reply.oneLine(recorder.stopReason()));
        }
        if (recorder == already) {
            // A second start without truncate joins the run already open; it
            // does not add a second start row to an index it did not begin.
            return Reply.of(0, "state=ok\n" + statusBody());
        }
        UiSnapshot current = source.current();
        if (current != null) {
            recorder.snapshot(current, UiTrigger.START);
            // The start row is written before the reply, so a ceiling or a disk
            // refusal on that very first file is reported here, not only later.
            recorder.awaitIdle();
        }
        if (!recorder.recording()) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "recording stopped: " + Reply.oneLine(recorder.stopReason()));
        }
        return Reply.of(0, "state=ok\n" + statusBody());
    }

    /**
     * Deletes the UI directory: the recorded run as well as the one-shot
     * {@code snapshot.<ext>} files. The caller pulls what it needs before this.
     */
    private Reply clear() {
        UiRecorder.stopActive("cleared", source.ring());
        File directory = new File(defaultRoot, "ui");
        int deleted = deleteTree(directory);
        UiRecorder.forget();
        if (directory.exists()) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "could not delete " + directory);
        }
        return Reply.keyValue(0, "state", "ok", "path",
                directory.getAbsolutePath(), "deleted", deleted);
    }

    /**
     * A clock marker: reads now and records the revision with trigger
     * {@code clock}, so a run can be aligned with another clock.
     */
    private Reply marker() {
        if (!source.available()) {
            return Reply.keyValue(400, "state", "failed", "why", "accessibility off");
        }
        UiRecorder recorder = UiRecorder.active();
        if (recorder == null) {
            return Reply.keyValue(400, "state", "failed", "why", "not recording");
        }
        UiSnapshot snapshot = source.snapshot("app", UiTrigger.CLOCK);
        if (snapshot == null) {
            return Reply.keyValue(400, "state", "failed", "why", "no readable window");
        }
        recorder.awaitIdle();
        return Reply.keyValue(0,
                "state", "ok",
                "device_ns", snapshot.device_ns,
                "revision", snapshot.revision,
                "n", recorder.lastN());
    }

    // --- gestures ----------------------------------------------------------

    /**
     * {@code ui_tap x y}: one instruction, with the same arming and reply as a
     * one-step sequence.
     */
    private Reply tap(Args extras) {
        Integer x = integer(extras, "x");
        Integer y = integer(extras, "y");
        if (x == null || y == null) {
            return Reply.keyValue(400, "error", "ui_tap needs whole-number x and y extras");
        }
        return gesture("tap " + x + " " + y);
    }

    /**
     * {@code ui_swipe x1 y1 x2 y2 [ms]}: one stroke, default duration 200 ms,
     * as the capture app.
     */
    private Reply swipe(Args extras) {
        Integer x1 = integer(extras, "x1");
        Integer y1 = integer(extras, "y1");
        Integer x2 = integer(extras, "x2");
        Integer y2 = integer(extras, "y2");
        if (x1 == null || y1 == null || x2 == null || y2 == null) {
            return Reply.keyValue(400, "error",
                    "ui_swipe needs whole-number x1, y1, x2 and y2 extras");
        }
        Integer ms = integer(extras, "ms");
        if (ms == null && extras.has("ms")) {
            return Reply.keyValue(400, "error", "ui_swipe ms must be a whole number");
        }
        if (ms == null) {
            ms = 200;
        }
        return gesture("swipe " + x1 + " " + y1 + " " + x2 + " " + y2 + " " + ms);
    }

    /**
     * {@code ui_sequence script}: the whole script in one call.
     *
     * <p>The script is parsed before anything is dispatched, so a typo at step 7
     * does not leave steps 1-6 done. The reply always carries the result code
     * and, when a step stopped the run or the parser rejected an instruction,
     * that instruction and the snapshot revision at the failure.
     */
    private Reply sequence(Args extras) {
        String script = extras.string("script");
        if (script == null || script.trim().isEmpty()) {
            script = extras.string(Args.ARG);
        }
        if (script == null || script.trim().isEmpty()) {
            return Reply.keyValue(400, "error",
                    "ui_sequence needs a script extra, such as "
                            + "\"tap 540 1200; text Alice; tap-id save\"");
        }
        return gesture(script);
    }

    /** Parses and runs a script, refusing rather than half-running a bad one. */
    private Reply gesture(String script) {
        if (!source.available()) {
            return outcome(UiOutcome.unavailable("accessibility off"));
        }
        UiSequenceRunner.Driver driver = source.gestures();
        if (driver == null) {
            return outcome(UiOutcome.unavailable("gestures are not available"));
        }
        UiSequence sequence;
        try {
            sequence = UiSequence.parse(script);
        } catch (UiSequence.Refusal refused) {
            return outcome(UiOutcome.refused(refused.step, refused.steps,
                    refused.instruction, Reply.oneLine(refused.getMessage())));
        } catch (IllegalArgumentException refused) {
            return outcome(UiOutcome.refused(Reply.oneLine(refused.getMessage())));
        }
        if (!SEQUENCING.compareAndSet(false, true)) {
            return outcome(UiOutcome.busy());
        }
        UiOutcome outcome;
        try {
            UiSequenceRunner runner = new UiSequenceRunner(driver,
                    action -> UiRecorder.recordAction(new File(defaultRoot, "ui"), action));
            outcome = runner.run(sequence);
        } finally {
            SEQUENCING.set(false);
        }
        return outcome(outcome);
    }

    /** The documented action-reply fields; empty strings keep every key present. */
    private static Reply outcome(UiOutcome outcome) {
        return Reply.keyValue(outcome.ok() ? 0 : 400,
                "result", outcome.code,
                "state", outcome.ok() ? "ok" : "failed",
                "step", outcome.step,
                "steps", outcome.steps,
                "instruction", outcome.instruction,
                "why", outcome.why,
                "revision", outcome.revision,
                "device_ns", outcome.device_ns);
    }

    /** A whole-number extra, or null when it is missing or not one. */
    private static Integer integer(Args extras, String name) {
        String raw = extras.string(name);
        if (raw == null || raw.trim().isEmpty()) {
            return null;
        }
        try {
            return Integer.valueOf(raw.trim());
        } catch (NumberFormatException notANumber) {
            return null;
        }
    }

    private static int deleteTree(File file) {
        if (!file.exists()) {
            return 0;
        }
        int deleted = 0;
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) {
                deleted += deleteTree(child);
            }
        }
        return file.delete() ? deleted + 1 : deleted;
    }

    /** A comma list of snapshot formats; blank means the documented default json. */
    private static List<UiFormat> formats(String value) {
        if (value == null || value.trim().isEmpty()) {
            return Collections.singletonList(UiFormat.JSON);
        }
        Set<UiFormat> chosen = new LinkedHashSet<>();
        for (String name : value.split(",", -1)) {
            UiFormat format = UiFormat.of(name);
            if (format == null) {
                throw new IllegalArgumentException("unknown format " + Reply.oneLine(name)
                        + " in formats; use xml, json or text");
            }
            chosen.add(format);
        }
        if (chosen.isEmpty()) {
            throw new IllegalArgumentException("formats must name at least one of xml, json, text");
        }
        return new ArrayList<>(chosen);
    }

    /**
     * The formats a recording writes: one name, a comma list, or {@code all}.
     *
     * <p>{@code all} writes one file per snapshot in each of the three
     * encodings; the index's {@code format} column says {@code all} and its
     * {@code bytes} is the sum of the three files.
     */
    private static List<UiFormat> recordFormats(String value) {
        if (value == null || value.trim().isEmpty()) {
            return Collections.singletonList(UiFormat.JSON);
        }
        String name = value.trim();
        if ("all".equalsIgnoreCase(name)) {
            List<UiFormat> all = new ArrayList<>();
            all.add(UiFormat.XML);
            all.add(UiFormat.JSON);
            all.add(UiFormat.TEXT);
            return all;
        }
        for (UiFormat format : UiFormat.values()) {
            if (UiEncoders.wire(format).equalsIgnoreCase(name)) {
                return Collections.singletonList(format);
            }
        }
        throw new IllegalArgumentException(
                "format must be json, xml, text or all, not " + value.trim());
    }

    /**
     * The canonical target, or a refusal when it is outside the app's own files
     * and cache directories.
     */
    private File target(String to, UiFormat format) throws IOException, Refused {
        File target;
        if (to == null || to.trim().isEmpty()) {
            target = new File(defaultRoot, "ui/snapshot." + UiEncoders.extension(format));
        } else {
            String path = to.trim();
            target = new File(path);
            if (!target.isAbsolute()) {
                target = new File(defaultRoot, path);
            }
            if (!hasExtension(target.getName())) {
                target = new File(target.getPath() + "." + UiEncoders.extension(format));
            }
        }
        File canonical = target.getCanonicalFile();
        if (canonical.isDirectory()) {
            throw new Refused("to names a directory; give a file path");
        }
        for (File root : roots) {
            File base;
            try {
                base = root.getCanonicalFile();
            } catch (IOException ignored) {
                // A directory that cannot be resolved cannot authorise a write.
                continue;
            }
            String prefix = base.getPath() + File.separator;
            if (canonical.getPath().startsWith(prefix)) {
                return canonical;
            }
        }
        throw new Refused("to must be inside the app's own files or cache directory");
    }

    private static boolean hasExtension(String name) {
        int dot = name.lastIndexOf('.');
        return dot > 0 && dot < name.length() - 1;
    }
}
