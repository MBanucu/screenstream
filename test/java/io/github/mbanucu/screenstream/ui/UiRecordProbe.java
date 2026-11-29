package io.github.mbanucu.screenstream.ui;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.attribute.PosixFilePermission;
import java.nio.file.attribute.PosixFilePermissions;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.Set;

import io.github.mbanucu.control.Args;
import io.github.mbanucu.control.Reply;

/**
 * The Java half of {@code test/test_ui_record.py}.
 *
 * <p>It drives {@link UiRecorder} and the recording half of {@link UiMethods}
 * against temporary directories, then leaves the index, event log and snapshot
 * files behind. The Python test reads them as a consumer would: it joins every
 * index row to a file, parses the event lines, and checks the ceiling, the
 * killed-process shape and redaction independently of the writer.
 *
 * <p>Usage: {@code java ... UiRecordProbe <output-directory>}.
 */
public final class UiRecordProbe {

    private static final List<String> SUMMARY = new ArrayList<>();

    private UiRecordProbe() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("usage: UiRecordProbe <output-directory>");
        }
        Path out = Paths.get(args[0]);
        Files.createDirectories(out);

        writer(out.resolve("writer").toFile());
        ceiling(out.resolve("ceiling").toFile());
        killed(out.resolve("killed").toFile());
        control(out.resolve("control").toFile());
        standalone(out.resolve("standalone").toFile());

        Files.write(out.resolve("summary.txt"),
                (String.join("\n", SUMMARY) + "\n").getBytes(StandardCharsets.UTF_8));
        System.out.println("ui record: index, events, atomic latest, all formats checked");
        System.out.println("ui record: ceiling, truncation/continuation, killed shape checked");
        System.out.println("ui record: ui_record/ui_clear/ui_marker/ui_start replies checked");
        System.out.println("ui record: actions.jsonl rows checked");
    }

    /** Index, events, latest, all three encodings and redaction. */
    private static void writer(File root) throws Exception {
        File jsonDir = new File(root, "json/ui");
        // An existing 0770 directory, like the app's own external files tree:
        // starting a recording must not narrow it below the group bits, or
        // adb shell (in ext_data_rw) can no longer pull the run.
        Files.createDirectories(jsonDir.toPath());
        Files.setPosixFilePermissions(jsonDir.toPath(),
                PosixFilePermissions.fromString("rwxrwx---"));
        UiRecorder recorder = UiRecorder.start(jsonDir,
                Collections.singletonList(UiFormat.JSON), 8L * 1024 * 1024, true, 0);
        check(recorder.recording(), "the json recorder did not start");
        checkGroupAccess(jsonDir, "json recording directory");
        note("writer_dir_mode", mode(jsonDir));
        UiEvent event = event(97123456789100L, 97123457L, 2048,
                "TYPE_WINDOW_CONTENT_CHANGED", 7, 42);
        Files.write(new File(root, "expected-event.ndjson").toPath(),
                (event.json() + "\n").getBytes(StandardCharsets.UTF_8));
        UiSnapshot first = snapshot(41, 97123456789012L, 97123456L);
        UiSnapshot second = snapshot(42, 97123456800000L, 97123458L);
        recorder.record(first, UiTrigger.START, Collections.emptyList());
        recorder.record(second, UiTrigger.CHANGE, Collections.singletonList(event));
        check(recorder.awaitIdle(), "the writer did not drain the json batch");
        UiRecorder.recordAction(jsonDir, new UiAction(97123456789012L, 97123456789062L,
                "tap", "tap 540 1200"));
        UiRecorder.recordAction(jsonDir, new UiAction(97123456789070L, 97123456789100L,
                "expect", "expect text=Done — failed"));
        check(recorder.awaitIdle(), "the writer did not drain the action batch");
        check(recorder.actionsWritten() == 2,
                "the recorder wrote " + recorder.actionsWritten() + " actions");
        note("actions_dir", jsonDir.getAbsolutePath());
        note("actions_written", recorder.actionsWritten());
        check(new File(jsonDir, "ui-00001.json").isFile(), "snapshot 1 is missing");
        check(new File(jsonDir, "ui-00002.json").isFile(), "snapshot 2 is missing");
        check(sameFile(new File(jsonDir, "ui-00002.json"),
                new File(jsonDir, "latest.json")),
                "latest.json does not match the newest snapshot");
        check(read(new File(jsonDir, "index.csv")).startsWith(
                "n,device_ns,wall_ms,revision,trigger,bytes,format\n"),
                "the index header is wrong");
        check(!read(new File(jsonDir, "index.csv")).contains("hunter2"),
                "the index carries view text");
        note("writer_dir", jsonDir.getAbsolutePath());
        note("writer_n", recorder.lastN());
        note("writer_bytes", recorder.bytes());
        recorder.stop("stopped", null, 10_000);
        check(!recorder.recording(), "the json recorder did not stop");
        note("writer_why", recorder.stopReason());

        // --- all three encodings: three files, one row, format=all ----------
        File allDir = new File(root, "all/ui");
        UiRecorder all = UiRecorder.start(allDir, Arrays.asList(
                UiFormat.XML, UiFormat.JSON, UiFormat.TEXT), 8L * 1024 * 1024, true, 0);
        checkGroupAccess(allDir, "all-formats recording directory");
        all.record(snapshot(43, 97123456810000L, 97123459L), UiTrigger.START,
                Collections.emptyList());
        all.awaitIdle();
        for (String ext : new String[] {"xml", "json", "txt"}) {
            check(new File(allDir, "ui-00001." + ext).isFile(), "all did not write " + ext);
            check(sameFile(new File(allDir, "ui-00001." + ext),
                    new File(allDir, "latest." + ext)), "all latest." + ext + " is stale");
        }
        String allIndex = read(new File(allDir, "index.csv"));
        check(allIndex.contains(",all\n"), "the all row is not labelled all");
        note("all_dir", allDir.getAbsolutePath());
        note("all_n", all.lastN());
        all.stop("stopped", null, 10_000);

        // --- continuing without truncate keeps numbering --------------------
        File continuedDir = new File(root, "continued/ui");
        UiRecorder firstRun = UiRecorder.start(continuedDir,
                Collections.singletonList(UiFormat.JSON), 8L * 1024 * 1024, true, 0);
        firstRun.record(snapshot(44, 97123456820000L, 97123460L), UiTrigger.START,
                Collections.emptyList());
        firstRun.awaitIdle();
        firstRun.stop("stopped", null, 10_000);
        UiRecorder continued = UiRecorder.start(continuedDir,
                Collections.singletonList(UiFormat.JSON), 8L * 1024 * 1024, false, 0);
        continued.record(snapshot(45, 97123456830000L, 97123461L), UiTrigger.REQUEST,
                Collections.emptyList());
        continued.awaitIdle();
        check(new File(continuedDir, "ui-00002.json").isFile(),
                "continuation did not write n=2 beside n=1");
        note("continued_dir", continuedDir.getAbsolutePath());
        note("continued_n", continued.lastN());
        continued.stop("stopped", null, 10_000);

        // --- truncate deletes the old run and starts at n=1 ----------------
        File truncatedDir = new File(root, "truncated/ui");
        UiRecorder before = UiRecorder.start(truncatedDir,
                Collections.singletonList(UiFormat.JSON), 8L * 1024 * 1024, true, 0);
        before.record(snapshot(46, 97123456840000L, 97123462L), UiTrigger.START,
                Collections.emptyList());
        before.record(snapshot(47, 97123456850000L, 97123463L), UiTrigger.CHANGE,
                Collections.emptyList());
        before.awaitIdle();
        before.stop("stopped", null, 10_000);
        UiRecorder truncated = UiRecorder.start(truncatedDir,
                Collections.singletonList(UiFormat.TEXT), 8L * 1024 * 1024, true, 0);
        truncated.record(snapshot(48, 97123456860000L, 97123464L), UiTrigger.CLOCK,
                Collections.emptyList());
        truncated.awaitIdle();
        check(new File(truncatedDir, "ui-00001.txt").isFile(), "truncate did not write n=1");
        check(!new File(truncatedDir, "ui-00002.json").exists(),
                "truncate left a previous snapshot behind");
        note("truncated_dir", truncatedDir.getAbsolutePath());
        note("truncated_n", truncated.lastN());
        String index = read(new File(truncatedDir, "index.csv"));
        check(index.contains(",clock,"), "the clock trigger is not in the index");
        truncated.stop("stopped", null, 10_000);
    }

    /** The writer stops itself at the byte ceiling, with every row still joinable. */
    private static void ceiling(File root) throws Exception {
        File dir = new File(root, "ui");
        long max = 4000;
        UiRecorder recorder = UiRecorder.start(dir, Collections.singletonList(UiFormat.JSON),
                max, true, 0);
        checkGroupAccess(dir, "ceiling recording directory");
        int written = 0;
        for (int i = 0; i < 100 && recorder.recording(); i++) {
            UiSnapshot snapshot = snapshot(100 + i, 97123457000000L + i * 1_000_000L,
                    97123500L + i);
            recorder.record(snapshot, UiTrigger.CHANGE, Collections.emptyList());
            recorder.awaitIdle();
            if (recorder.lastN() > written) {
                written = (int) recorder.lastN();
            }
        }
        check(!recorder.recording(), "the ceiling did not stop the recording");
        check("ceiling".equals(recorder.stopReason()),
                "the ceiling reason is " + recorder.stopReason());
        check(recorder.bytes() <= max, "the recording holds " + recorder.bytes()
                + " bytes, over its " + max + "-byte ceiling");
        check(written > 0, "the ceiling stopped before writing anything");
        note("ceiling_dir", dir.getAbsolutePath());
        note("ceiling_max", max);
        note("ceiling_bytes", recorder.bytes());
        note("ceiling_n", written);
        note("ceiling_why", recorder.stopReason());
        recorder.stop("probe", null, 1000);
    }

    /**
     * A killed process leaves a partial index line, a partial event line and an
     * orphan snapshot; the next run must append, not glue, and must not reuse an
     * n that an orphan file already owns.
     */
    private static void killed(File root) throws Exception {
        File dir = new File(root, "ui");
        Files.createDirectories(dir.toPath());
        Files.write(new File(dir, "index.csv").toPath(),
                ("n,device_ns,wall_ms,revision,trigger,bytes,format\n"
                        + "1,100,1000,1,change,123,json\n"
                        + "9,999,9").getBytes(StandardCharsets.UTF_8));
        Files.write(new File(dir, "events.ndjson").toPath(),
                ("{\"v\":1}\n{\"v\":1,\"n\":2").getBytes(StandardCharsets.UTF_8));
        Files.write(new File(dir, "ui-00001.json").toPath(),
                "{}".getBytes(StandardCharsets.UTF_8));
        Files.write(new File(dir, "ui-00007.json").toPath(),
                "{}".getBytes(StandardCharsets.UTF_8));

        UiRecorder recorder = UiRecorder.start(dir, Collections.singletonList(UiFormat.JSON),
                8L * 1024 * 1024, false, 0);
        check(recorder.recording(), "the recorder did not start over a killed run");
        UiEvent event = event(97123456789100L, 97123457L, 2048,
                "TYPE_WINDOW_CONTENT_CHANGED", 7, 77);
        recorder.record(snapshot(77, 97123456789012L, 97123456L), UiTrigger.CHANGE,
                Collections.singletonList(event));
        recorder.awaitIdle();
        check(new File(dir, "ui-00008.json").isFile(),
                "the recorder reused an orphan n instead of starting at 8");
        check(new File(dir, "ui-00007.json").isFile(), "the orphan snapshot was deleted");
        note("killed_dir", dir.getAbsolutePath());
        note("killed_n", recorder.lastN());
        recorder.stop("stopped", null, 10_000);
    }

    /** The control methods over a fake source and the app's own files directory. */
    private static void control(File root) throws Exception {
        UiRecorder.stopActive("probe", null);
        File files = new File(root, "files");
        File cache = new File(root, "cache");
        Files.createDirectories(files.toPath());
        Files.createDirectories(cache.toPath());
        FakeSource source = new FakeSource(snapshot(41, 97123456789012L, 97123456L));
        UiMethods methods = new UiMethods(source, files, cache);

        // --- off is still refused for a start, but clear/off always work ----
        source.available = false;
        Reply disabled = call(methods, "ui_record", Args.EMPTY);
        check(disabled.code == 400 && disabled.data.contains("accessibility off"),
                "a start with the service off was not refused: " + disabled.data);
        Reply off = call(methods, "ui_record",
                Args.builder().put("off", true).build());
        eq(0, off.code);
        check(off.data.contains("record=off"), "ui_record off did not say off: " + off.data);
        Reply cleared0 = call(methods, "ui_clear", Args.EMPTY);
        eq(0, cleared0.code);
        note("clear_empty", cleared0.data.replace("\n", " | "));

        // --- a default start, then the three triggers ----------------------
        source.available = true;
        Reply started = call(methods, "ui_record", Args.EMPTY);
        eq(0, started.code);
        check(started.data.contains("record=on"), "ui_record did not start: " + started.data);
        check(started.data.contains("record_format=json"), "default format is not json");
        UiRecorder recorder = UiRecorder.active();
        check(recorder != null && recorder.recording(), "no active recorder after ui_record");
        recorder.awaitIdle();
        note("record_path", recorder.directory().getAbsolutePath());
        note("record_start_n", recorder.lastN());

        Reply oneShot = call(methods, "ui", Args.builder().put("format", "json").build());
        eq(0, oneShot.code);
        recorder.awaitIdle();
        Reply marker = call(methods, "ui_marker", Args.EMPTY);
        eq(0, marker.code);
        check(marker.data.contains("n="), "ui_marker did not report n: " + marker.data);
        note("marker", marker.data.replace("\n", " | "));

        Reply same = call(methods, "ui_record", Args.EMPTY);
        eq(0, same.code);
        check(same.data.contains("record_n=3"),
                "a second start without truncate added a row: " + same.data);

        Reply status = call(methods, "ui_status", Args.EMPTY);
        eq(0, status.code);
        check(status.data.contains("record=on"), "status does not say recording: " + status.data);
        check(status.data.contains("record_n=3"),
                "status n is not three snapshots: " + status.data);
        check(status.data.contains("record_why=-"), "a running record has a reason: " + status.data);
        note("record_status", status.data.replace("\n", " | "));

        Reply stopped = call(methods, "ui_record",
                Args.builder().put("off", true).build());
        eq(0, stopped.code);
        check(stopped.data.contains("record=off"), "ui_record off did not stop: " + stopped.data);
        check(stopped.data.contains("record_why=stopped"),
                "the manual stop reason is missing: " + stopped.data);
        Files.copy(new File(files, "ui/index.csv").toPath(),
                root.toPath().resolve("index-first.csv"),
                java.nio.file.StandardCopyOption.REPLACE_EXISTING);

        // --- all formats, truncate, and the ceiling reason -----------------
        Reply all = call(methods, "ui_record", Args.builder()
                .put("format", "all").put("truncate", true).build());
        eq(0, all.code);
        UiRecorder allRecorder = UiRecorder.active();
        check(allRecorder != null, "the all recorder did not start");
        allRecorder.awaitIdle();
        check(allRecorder.lastN() == 1, "truncate did not restart at n=1");
        for (String ext : new String[] {"xml", "json", "txt"}) {
            check(new File(allRecorder.directory(), "ui-00001." + ext).isFile(),
                    "all did not write " + ext);
        }
        Reply badFormat = call(methods, "ui_record",
                Args.builder().put("format", "gif").build());
        eq(400, badFormat.code);
        Reply badMax = call(methods, "ui_record",
                Args.builder().put("max", 0).build());
        eq(400, badMax.code);
        call(methods, "ui_record", Args.builder().put("off", true).build());

        // A tiny ceiling through the method reports the reason rather than
        // filling the directory.
        Reply small = call(methods, "ui_record", Args.builder()
                .put("truncate", true).put("max", 5000L).build());
        eq(0, small.code);
        UiRecorder tiny = UiRecorder.active();
        for (int i = 0; i < 20 && tiny.recording(); i++) {
            tiny.snapshot(snapshot(200 + i, 97123458000000L + i * 1_000_000L,
                    97123600L + i), UiTrigger.CHANGE);
            tiny.awaitIdle();
        }
        check(!tiny.recording(), "the method's ceiling did not stop the recording");
        Reply ceilingStatus = call(methods, "ui_status", Args.EMPTY);
        check(ceilingStatus.data.contains("record=off"), "status says recording at the ceiling");
        check(ceilingStatus.data.contains("record_why=ceiling"),
                "status does not report the ceiling: " + ceilingStatus.data);
        note("ceiling_status", ceilingStatus.data.replace("\n", " | "));

        // --- ui_start record:b:true and ui_stop close the run --------------
        Reply stream = call(methods, "ui_start", Args.builder()
                .put("port", 0).put("record", true).put("record_truncate", true)
                .put("record_format", "xml").build());
        eq(0, stream.code);
        check(stream.data.contains("record=on"), "ui_start did not record: " + stream.data);
        check(stream.data.contains("record_format=xml"),
                "ui_start ignored record_format: " + stream.data);
        Reply streamOff = call(methods, "ui_stop", Args.EMPTY);
        eq(0, streamOff.code);
        check(streamOff.data.contains("record=off"), "ui_stop left the recording open");

        // --- a bad record_format refuses before the port is bound -----------
        Reply badStart = call(methods, "ui_start", Args.builder()
                .put("port", 0).put("record", true).put("record_format", "gif").build());
        eq(400, badStart.code);
        check(UiServer.active() == null, "a refused record start left a listening server");

        Reply cleared = call(methods, "ui_clear", Args.EMPTY);
        eq(0, cleared.code);
        check(!new File(files, "ui").exists(), "ui_clear left the directory behind");
        Reply afterClear = call(methods, "ui_status", Args.EMPTY);
        check(afterClear.data.contains("record_path=-"),
                "status still names a cleared directory: " + afterClear.data);
        note("after_clear", afterClear.data.replace("\n", " | "));
        note("control_dir", new File(files, "ui").getAbsolutePath());
    }

    /** With no recording open, an action still lands in the UI directory. */
    private static void standalone(File root) throws Exception {
        UiRecorder.stopActive("probe", null);
        File dir = new File(root, "ui");
        check(UiRecorder.active() == null, "a recorder was still active for the standalone write");
        UiRecorder.recordAction(dir, new UiAction(5000L, 5100L, "back", "back"));
        File actions = new File(dir, UiRecorder.ACTIONS);
        check(actions.isFile(), "the standalone action file is missing");
        check(read(actions).endsWith("\n"), "the standalone action line is not terminated");
        note("standalone_dir", dir.getAbsolutePath());
    }

    private static Reply call(UiMethods methods, String method, Args args) {
        Reply reply = methods.handle(method, args);
        check(reply != null, method + " was not handled");
        return reply;
    }

    private static UiEvent event(long deviceNs, long eventMs, int type, String typeName,
            int windowId, long snapshot) {
        UiEventRing ring = new UiEventRing();
        UiEvent event = ring.append(deviceNs, eventMs, type, typeName, "com.example",
                "android.widget.FrameLayout",
                Collections.singletonList("CONTENT_CHANGE_TYPE_SUBTREE"), windowId);
        event.snapshot(snapshot);
        return event;
    }

    private static UiSnapshot snapshot(long revision, long deviceNs, long eventMs) {
        UiNode title = UiNode.builder()
                .id("com.example:id/title")
                .cls("android.widget.TextView")
                .pkg("com.example")
                .text("Hello")
                .bounds(0, 0, 1080, 120)
                .build();
        UiNode pin = UiNode.builder()
                .id("com.example:id/pin")
                .cls("android.widget.EditText")
                .pkg("com.example")
                .text("hunter2")
                .desc("secret")
                .bounds(0, 120, 1080, 240)
                .password(true)
                .build();
        UiNode root = UiNode.builder()
                .cls("android.widget.FrameLayout")
                .pkg("com.example")
                .bounds(0, 0, 1080, 2400)
                .add(title)
                .add(pin)
                .build();
        return new UiSnapshot(deviceNs, eventMs, revision,
                new int[] {1080, 2400}, 0, "com.example", "app", root);
    }

    private static boolean sameFile(File first, File second) throws IOException {
        return Arrays.equals(Files.readAllBytes(first.toPath()),
                Files.readAllBytes(second.toPath()));
    }

    private static String read(File file) throws IOException {
        return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
    }

    private static void note(String key, Object value) {
        SUMMARY.add(key + "=" + String.valueOf(value).replace('\n', '|'));
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }

    /** Group read and execute must survive a recording start. */
    private static void checkGroupAccess(File directory, String label) throws IOException {
        Set<PosixFilePermission> permissions =
                Files.getPosixFilePermissions(directory.toPath());
        check(permissions.contains(PosixFilePermission.GROUP_READ)
                        && permissions.contains(PosixFilePermission.GROUP_EXECUTE),
                label + " lost its group bits: " + PosixFilePermissions.toString(permissions));
    }

    private static String mode(File directory) throws IOException {
        return PosixFilePermissions.toString(
                Files.getPosixFilePermissions(directory.toPath()));
    }

    private static void eq(Object expected, Object actual) {
        if (expected == null ? actual != null : !expected.equals(actual)) {
            throw new AssertionError("expected " + expected + ", got " + actual);
        }
    }

    private static final class FakeSource implements UiMethods.Source {
        final UiSnapshot snapshot;
        final UiEventRing ring = new UiEventRing();
        boolean available = true;
        String scope;

        FakeSource(UiSnapshot snapshot) {
            this.snapshot = snapshot;
        }

        @Override
        public boolean available() {
            return available;
        }

        @Override
        public UiSnapshot snapshot(String scope) {
            return snapshot(scope, UiTrigger.REQUEST);
        }

        @Override
        public UiSnapshot snapshot(String scope, UiTrigger trigger) {
            this.scope = scope;
            UiRecorder recorder = UiRecorder.active();
            if (recorder != null) {
                recorder.snapshot(snapshot, trigger);
            }
            return snapshot;
        }

        @Override
        public UiSnapshot current() {
            return snapshot;
        }

        @Override
        public int eventCount() {
            return ring.size();
        }

        @Override
        public List<UiEvent> events(int limit, boolean since, long revision) {
            return ring.recent(limit, since, revision);
        }

        @Override
        public UiEventRing ring() {
            return ring;
        }
    }
}
