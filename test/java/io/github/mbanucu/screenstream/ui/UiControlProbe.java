package io.github.mbanucu.screenstream.ui;

import java.io.File;
import java.io.IOException;
import java.net.ServerSocket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

import io.github.mbanucu.control.Args;
import io.github.mbanucu.control.Reply;

/**
 * The Java half of {@code test/test_ui_control.py}.
 *
 * <p>It drives {@link UiMethods} with a fake source and a temporary directory, so
 * the one-shot methods, the disabled reply, the path refusal, the atomic write
 * and the event ring are checked without an Android runtime. The Python test
 * parses the files it leaves behind, which keeps the check honest about what a
 * caller can read.
 *
 * <p>Usage: {@code java ... UiControlProbe <output-directory>}.
 */
public final class UiControlProbe {

    private UiControlProbe() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("usage: UiControlProbe <output-directory>");
        }
        Path out = Paths.get(args[0]);
        Files.createDirectories(out);
        Path base = out.resolve("app");
        File files = base.resolve("files").toFile();
        File cache = base.resolve("cache").toFile();
        Files.createDirectories(files.toPath());
        Files.createDirectories(cache.toPath());

        FakeSource source = new FakeSource(snapshot());
        UiMethods methods = new UiMethods(source, files, cache);

        // --- the service is off: no read, no enable, the documented reply ----
        source.available = false;
        Reply disabled = call(methods, "ui", Args.EMPTY);
        eq(400, disabled.code);
        eq("state=failed\nwhy=accessibility off", disabled.data);

        Reply offStatus = call(methods, "ui_status", Args.EMPTY);
        eq(0, offStatus.code);
        eq("ui=off\nrevision=0\nsnapshot_ns=0\nevents=0\nclients=0\n"
                + "ui_port=-\nui_clients=0\nui_dropped=0\n"
                + "record=off\nrecord_path=-\nrecord_format=-\nrecord_n=0\n"
                + "record_bytes=0\nrecord_max=268435456\nrecord_why=-", offStatus.data);

        // --- ui_start/ui_stop are refused while the service is off ----------
        Reply offStart = call(methods, "ui_start", Args.EMPTY);
        eq(400, offStart.code);
        eq("state=failed\nwhy=accessibility off", offStart.data);
        Reply offStop = call(methods, "ui_stop", Args.EMPTY);
        eq(400, offStop.code);
        eq("state=failed\nwhy=accessibility off", offStop.data);
        check(UiServer.active() == null, "a refused start opened a server");

        // --- missing format means xml at the default path -------------------
        source.available = true;
        source.scope = null;
        Reply xml = call(methods, "ui", Args.EMPTY);
        eq(0, xml.code);
        File xmlFile = new File(field(xml.data, "path"));
        check(xmlFile.isFile(), "the default xml file was not written");
        eq(files.getCanonicalFile().toPath().resolve("ui/snapshot.xml").toFile()
                .getCanonicalFile(), xmlFile.getCanonicalFile());
        eq("ok", field(xml.data, "state"));
        eq("xml", field(xml.data, "format"));
        eq("97123456789012", field(xml.data, "device_ns"));
        eq("41", field(xml.data, "revision"));
        eq(Long.toString(xmlFile.length()), field(xml.data, "bytes"));
        check(read(xmlFile).contains("<hierarchy"), "xml is not a hierarchy");
        eq("app", source.scope);

        // --- format chooses the extension and the encoder -------------------
        Reply json = call(methods, "ui", Args.builder().put("format", "JSON").build());
        eq(0, json.code);
        eq("json", field(json.data, "format"));
        File jsonFile = new File(field(json.data, "path"));
        check(jsonFile.getName().endsWith("snapshot.json"), "json extension did not follow format");
        check(read(jsonFile).startsWith("{\"v\":1"), "json is not the versioned tree");
        eq(Long.toString(jsonFile.length()), field(json.data, "bytes"));

        Reply text = call(methods, "ui", Args.builder().put("format", "text").build());
        eq(0, text.code);
        eq("text", field(text.data, "format"));
        File textFile = new File(field(text.data, "path"));
        check(textFile.getName().endsWith("snapshot.txt"), "text extension did not follow format");
        eq("Hello\n", read(textFile));

        // --- a relative to is under the default root, and gets the extension -
        Reply relative = call(methods, "ui", Args.builder()
                .put("format", "json").put("to", "custom/screen").build());
        eq(0, relative.code);
        File relativeFile = new File(field(relative.data, "path"));
        eq(files.getCanonicalFile().toPath().resolve("custom/screen.json").toFile()
                .getCanonicalFile(), relativeFile.getCanonicalFile());
        check(read(relativeFile).startsWith("{\"v\":1"), "relative json was not written");

        // --- a to inside the app cache is allowed ---------------------------
        File cacheTarget = new File(cache, "ui/cache.xml");
        Reply cached = call(methods, "ui", Args.builder()
                .put("format", "xml").put("to", cacheTarget.getAbsolutePath()).build());
        eq(0, cached.code);
        eq(cacheTarget.getCanonicalPath(), new File(field(cached.data, "path"))
                .getCanonicalPath());
        check(cacheTarget.isFile(), "an explicit cache path was not written");

        // --- scope is passed through; an unknown one is refused -------------
        source.scope = null;
        Reply all = call(methods, "ui", Args.builder().put("scope", "all").build());
        eq(0, all.code);
        eq("all", source.scope);
        Reply badScope = call(methods, "ui", Args.builder().put("scope", "screen").build());
        eq(400, badScope.code);
        check(badScope.data.contains("scope must be app or all"), "bad scope was not refused");

        // --- a missing/unknown format is a 400, not a default ---------------
        Reply badFormat = call(methods, "ui", Args.builder().put("format", "gif").build());
        eq(400, badFormat.code);
        check(badFormat.data.startsWith("error=unknown format gif"),
                "unknown format reply was " + badFormat.data);

        // --- a to outside the app's directories is refused ------------------
        File outside = out.resolve("outside.xml").toFile();
        Reply refused = call(methods, "ui", Args.builder()
                .put("to", outside.getAbsolutePath()).build());
        eq(400, refused.code);
        check(refused.data.startsWith("error=refused: to must be inside"),
                "outside to reply was " + refused.data);
        check(!outside.exists(), "a refused path was written");

        File escape = new File(files, "../escape.xml");
        Reply traversal = call(methods, "ui", Args.builder()
                .put("to", escape.getPath()).build());
        eq(400, traversal.code);
        check(traversal.data.startsWith("error=refused:"), "traversal was not refused");

        File directory = new File(files, "dir.xml");
        Files.createDirectories(directory.toPath());
        Reply directoryReply = call(methods, "ui", Args.builder()
                .put("to", directory.getAbsolutePath()).build());
        eq(400, directoryReply.code);
        check(directoryReply.data.contains("to names a directory"),
                "directory target was not refused");

        // --- the atomic write keeps the old target until the rename ---------
        File atomic = new File(files, "atomic.txt");
        Files.write(atomic.toPath(), "old".getBytes(StandardCharsets.UTF_8));
        UiFiles.write(atomic, stream -> {
            eq("old", read(atomic));
            stream.write("half".getBytes(StandardCharsets.UTF_8));
            eq("old", read(atomic));
            stream.write("-rest".getBytes(StandardCharsets.UTF_8));
        });
        eq("half-rest", read(atomic));
        check(noTemporaryFiles(files), "an atomic write left a temporary behind");

        File fresh = new File(files, "fresh/data.bin");
        UiFiles.write(fresh, stream -> {
            check(!fresh.exists(), "a fresh target appeared before the rename");
            stream.write(new byte[] {1, 2, 3});
        });
        eq(3, (int) fresh.length());
        eq(4, (int) UiFiles.write(fresh, stream -> stream.write(new byte[] {4, 5, 6, 7})));

        // --- the event ring: bounded, newest last, no text -----------------
        UiEventRing ring = new UiEventRing();
        for (int i = 0; i < 600; i++) {
            UiEvent event = ring.append(1_000 + i, 900 + i, 2048,
                    "TYPE_WINDOW_CONTENT_CHANGED", "com.example",
                    "android.widget.FrameLayout",
                    Collections.singletonList("CONTENT_CHANGE_TYPE_SUBTREE"), 7);
            if (i % 10 == 0) {
                event.snapshot(100 + i / 10);
            }
        }
        eq(UiEventRing.CAPACITY, ring.size());
        eq(600L, ring.newest().n);
        List<UiEvent> newest = ring.recent(3, false, 0);
        eq(3, newest.size());
        eq(598L, newest.get(0).n);
        eq(600L, newest.get(2).n);
        check(ring.recent(0, false, 0).isEmpty(), "n=0 returned events");

        List<UiEvent> since = ring.recent(512, true, 150);
        eq(99, since.size());
        eq(502L, since.get(0).n);
        eq(600L, since.get(99 - 1).n);
        eq(151L, since.get(9).snapshot());

        StringBuilder lines = new StringBuilder();
        for (UiEvent event : ring.recent(512, false, 0)) {
            String line = event.json();
            check(line.length() < 512, "event line is not small: " + line.length());
            check(!line.contains("\"text\""), "event line carries view text");
            check(!line.contains("hunter2"), "event line carries a password");
            lines.append(line).append('\n');
        }
        Files.write(out.resolve("events.ndjson"), lines.toString().getBytes(StandardCharsets.UTF_8));
        Files.write(out.resolve("ring.txt"), ("size=" + ring.size() + "\nnewest="
                + ring.newest().n + "\n").getBytes(StandardCharsets.UTF_8));

        // --- ui_events serves the ring, newest last ------------------------
        source.ring = ring;
        Reply lastTwo = call(methods, "ui_events", Args.builder().put("n", 2).build());
        eq(0, lastTwo.code);
        String[] two = lastTwo.data.split("\n");
        eq(2, two.length);
        check(two[0].startsWith("event={"), "an event line is not prefixed: " + two[0]);
        check(two[1].contains("\"n\":600"), "the newest event is not last: " + two[1]);
        check(two[0].contains("\"n\":599"), "the event before newest is wrong: " + two[0]);

        Reply none = call(methods, "ui_events", Args.builder().put("n", 0).build());
        eq(0, none.code);
        eq("", none.data);

        Reply tooMany = call(methods, "ui_events", Args.builder().put("n", 513).build());
        eq(400, tooMany.code);
        check(tooMany.data.contains("n must be 0..512"), "n bound was not enforced");

        Reply filtered = call(methods, "ui_events", Args.builder()
                .put("n", 512).put("since", 150L).build());
        eq(0, filtered.code);
        String[] filteredLines = filtered.data.split("\n");
        eq(99, filteredLines.length);
        check(filteredLines[0].contains("\"n\":502"), "since did not begin after the revision");
        check(filteredLines[filteredLines.length - 1].contains("\"n\":600"),
                "since did not keep the newest event");

        // --- ui_status is the cheap poll -----------------------------------
        Reply status = call(methods, "ui_status", Args.EMPTY);
        eq(0, status.code);
        eq("ui=on\nrevision=41\nsnapshot_ns=97123456789012\nevents=512\nclients=0\n"
                + "ui_port=-\nui_clients=0\nui_dropped=0\n"
                + "record=off\nrecord_path=-\nrecord_format=-\nrecord_n=0\n"
                + "record_bytes=0\nrecord_max=268435456\nrecord_why=-", status.data);

        // --- ui_start binds 7102 by default and is idempotent --------------
        eq(7102, UiServer.PORT);
        // A fake 7101 listener stands in for the pixel stream: starting and
        // stopping the UI server must not touch it.
        try (ServerSocket pixel = new ServerSocket(0)) {
            pixel.setReuseAddress(true);
            // An ephemeral UI port keeps this hermetic even when 7102 is busy.
            Reply started = call(methods, "ui_start",
                    Args.builder().put("port", 0).build());
            eq(0, started.code);
            check(started.data.startsWith("state=ok\n"), "start did not say ok: " + started.data);
            int uiPort = Integer.parseInt(field(started.data, "ui_port"));
            check(uiPort > 0, "start did not bind a port: " + started.data);
            eq("0", field(started.data, "ui_clients"));
            eq("0", field(started.data, "ui_dropped"));
            check(UiServer.activePort() == uiPort, "activePort disagrees with the reply");

            Reply again = call(methods, "ui_start", Args.EMPTY);
            eq(0, again.code);
            eq(Integer.toString(uiPort), field(again.data, "ui_port"));

            Reply running = call(methods, "ui_status", Args.EMPTY);
            eq(Integer.toString(uiPort), field(running.data, "ui_port"));
            eq("0", field(running.data, "clients"));

            Reply stopped = call(methods, "ui_stop", Args.EMPTY);
            eq(0, stopped.code);
            eq("-", field(stopped.data, "ui_port"));
            eq("0", field(stopped.data, "ui_clients"));
            Reply stoppedAgain = call(methods, "ui_stop", Args.EMPTY);
            eq(0, stoppedAgain.code);
            eq(stopped.data, stoppedAgain.data);
            check(UiServer.active() == null, "a stopped server is still active");
            check(!pixel.isClosed(), "stopping the UI stream closed the fake pixel listener");
            check(pixel.getLocalPort() > 0, "the fake pixel listener lost its port");
        }

        System.out.println("ui control: one-shot snapshots, events and atomic writes checked");
        System.out.println("ui control: start/stop idempotence, refusal and pixel isolation checked");
    }

    private static Reply call(UiMethods methods, String method, Args args) {
        Reply reply = methods.handle(method, args);
        check(reply != null, method + " was not handled");
        return reply;
    }

    private static String field(String data, String key) {
        for (String line : data.split("\n", -1)) {
            int split = line.indexOf('=');
            if (split > 0 && key.equals(line.substring(0, split))) {
                return line.substring(split + 1);
            }
        }
        throw new AssertionError("no " + key + " in " + data);
    }

    private static String read(File file) throws IOException {
        return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8);
    }

    private static boolean noTemporaryFiles(File directory) {
        File[] names = directory.listFiles();
        if (names == null) {
            return true;
        }
        for (File name : names) {
            if (name.getName().endsWith(".tmp")) {
                return false;
            }
        }
        return true;
    }

    private static UiSnapshot snapshot() {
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
        return new UiSnapshot(97123456789012L, 97123456L, 41L,
                new int[] {1080, 2400}, 0, "com.example", "app", root);
    }

    private static final class FakeSource implements UiMethods.Source {
        final UiSnapshot snapshot;
        UiEventRing ring = new UiEventRing();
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
            this.scope = scope;
            return snapshot;
        }

        @Override
        public UiSnapshot current() {
            return available ? snapshot : null;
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

    private static void eq(long expected, long actual) {
        if (expected != actual) {
            throw new AssertionError("expected " + expected + ", got " + actual);
        }
    }

    private static void eq(String expected, String actual) {
        if (!expected.equals(actual)) {
            throw new AssertionError("expected [" + expected + "], got [" + actual + "]");
        }
    }

    private static void eq(Object expected, Object actual) {
        if (expected == null ? actual != null : !expected.equals(actual)) {
            throw new AssertionError("expected [" + expected + "], got [" + actual + "]");
        }
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }
}
