package io.github.mbanucu.screenstream.ui;

import java.io.IOException;
import java.io.InputStream;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicReference;
import java.util.logging.Handler;
import java.util.logging.LogRecord;
import java.util.logging.Logger;

/**
 * The Java half of {@code test/test_ui_server.py}.
 *
 * <p>It checks the header byte for byte in all four message kinds, drives a real
 * loopback {@link UiServer} with two clients, a history replay, a slow client and
 * a stalled one, and writes the frames it built. The Python test parses those
 * frames independently, so the check is not only the Java encoder agreeing with
 * itself.
 *
 * <p>Usage: {@code java ... UiServerProbe <output-directory>}.
 */
public final class UiServerProbe {

    private static final List<String> SUMMARY = new ArrayList<>();

    private UiServerProbe() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("usage: UiServerProbe <output-directory>");
        }
        Path out = Paths.get(args[0]);
        Path frames = out.resolve("frames");
        Files.createDirectories(frames);

        UiSnapshot base = snapshot(41, 97123456789012L, 97123456L, "Hello from the probe");
        for (UiFormat format : UiFormat.values()) {
            byte[] frame = UiWire.snapshot(base, format);
            UiWire.Message parsed = UiWire.parse(frame);
            eq(UiWire.VERSION, parsed.header.version, "snapshot " + format + " version");
            eq(UiWire.FLAG_SNAPSHOT, parsed.header.flags, "snapshot " + format + " flags");
            eq(base.device_ns, parsed.header.device_ns, "snapshot device_ns");
            eq(base.event_time_ms, parsed.header.event_time_ms, "snapshot event_time_ms");
            eq(base.revision, parsed.header.revision, "snapshot revision");
            eq(UiWire.formatCode(format), parsed.header.format, "snapshot format code");
            eq(0, parsed.header.type, "snapshot type");
            eq(UiEncoders.encode(base, format), parsed.text(), "snapshot payload");
            Files.write(frames.resolve("snapshot-" + UiEncoders.wire(format) + ".bin"), frame);
            note("snapshot_" + UiEncoders.wire(format) + "_format", parsed.header.format);
            note("snapshot_" + UiEncoders.wire(format) + "_bytes", frame.length);
        }
        note("header_bytes", UiWire.HEADER_BYTES);
        note("version", UiWire.VERSION);

        UiEventRing ring = new UiEventRing();
        UiEvent event = ring.append(97123456789100L, 97123457L, 2048,
                "TYPE_WINDOW_CONTENT_CHANGED", "com.example",
                "android.widget.FrameLayout",
                Collections.singletonList("CONTENT_CHANGE_TYPE_SUBTREE"), 7);
        event.snapshot(41);
        byte[] eventFrame = UiWire.event(event);
        UiWire.Message eventMessage = UiWire.parse(eventFrame);
        eq(UiWire.FLAG_EVENT, eventMessage.header.flags, "event flags");
        eq(UiWire.FORMAT_EVENT_JSON, eventMessage.header.format, "event format code");
        eq(2048, eventMessage.header.type, "event type");
        eq(41L, eventMessage.header.revision, "event revision");
        eq(event.device_ns, eventMessage.header.device_ns, "event device_ns");
        eq(event.event_time_ms, eventMessage.header.event_time_ms, "event event_time_ms");
        eq(event.json(), eventMessage.text(), "event payload");
        Files.write(frames.resolve("event.bin"), eventFrame);
        note("event_format", eventMessage.header.format);
        note("event_type", eventMessage.header.type);

        // --- a consumer refuses what it cannot read, with a sentence --------
        byte[] wrongMagic = eventFrame.clone();
        wrongMagic[0] = 'X';
        try {
            UiWire.parse(wrongMagic);
            throw new AssertionError("a wrong magic was accepted");
        } catch (UiWire.BadFrame refused) {
            note("wrong_magic", refused.getMessage());
        }
        byte[] wrongVersion = eventFrame.clone();
        wrongVersion[4] = 0;
        wrongVersion[5] = 2;
        try {
            UiWire.parse(wrongVersion);
            throw new AssertionError("a wrong version was accepted");
        } catch (UiWire.BadFrame refused) {
            note("wrong_version", refused.getMessage());
        }

        try {
            fanOut();
            history();
            eventQueue();
            slowClient();
            stalledClient();
        } finally {
            UiServer.stop();
        }

        Files.write(out.resolve("summary.txt"),
                (String.join("\n", SUMMARY) + "\n").getBytes(StandardCharsets.UTF_8));
        System.out.println("ui server: framing, fan-out, history, backpressure and a clean stall checked");
    }

    /** Two clients on a real loopback socket see the same revision and event. */
    private static void fanOut() throws Exception {
        UiServer.stop();
        UiEventRing ring = new UiEventRing();
        UiSnapshot base = snapshot(41, 97123456789012L, 97123456L, "initial");
        AtomicReference<UiSnapshot> current = new AtomicReference<>(base);
        UiServer server = UiServer.start(0, true,
                Collections.singletonList(UiFormat.JSON), 0, current::get, ring);
        check(server != null, "the server did not start");
        check(server.port() > 0, "the server did not bind a portable port");

        try (UiClient first = UiClient.connect(server.port(), 2000);
             UiClient second = UiClient.connect(server.port(), 2000)) {
            UiWire.Message firstInitial = first.read(2000);
            UiWire.Message secondInitial = second.read(2000);
            eq(41L, firstInitial.header.revision, "first initial revision");
            eq(41L, secondInitial.header.revision, "second initial revision");
            eq(Arrays.toString(firstInitial.payload), Arrays.toString(secondInitial.payload),
                    "the two initial snapshots differ");

            UiSnapshot changed = snapshot(42, 97123456790000L, 97123458L, "changed");
            current.set(changed);
            UiEvent caused = ring.append(97123456790100L, 97123458L, 4096,
                    "TYPE_WINDOW_STATE_CHANGED", "com.example",
                    "android.widget.Button",
                    Collections.emptyList(), 9);
            caused.snapshot(42);
            server.publish(changed);

            UiWire.Message firstSnapshot = first.read(2000);
            UiWire.Message firstEvent = first.read(2000);
            UiWire.Message secondSnapshot = second.read(2000);
            UiWire.Message secondEvent = second.read(2000);
            eq(42L, firstSnapshot.header.revision, "first live revision");
            eq(42L, secondSnapshot.header.revision, "second live revision");
            eq(Arrays.toString(firstSnapshot.payload), Arrays.toString(secondSnapshot.payload),
                    "the two live snapshots differ");
            eq(caused.json(), firstEvent.text(), "first event payload");
            eq(caused.json(), secondEvent.text(), "second event payload");
            eq(firstEvent.header.revision, secondEvent.header.revision,
                    "the two event revisions differ");
            note("fanout", "ok");
            note("fanout_clients", server.clients());
        } finally {
            server.close();
        }
    }

    /** Attach with history=3 replays the last three ring records, newest last. */
    private static void history() throws Exception {
        UiServer.stop();
        UiEventRing ring = new UiEventRing();
        for (int i = 1; i <= 5; i++) {
            UiEvent event = ring.append(1000 + i, 900 + i, 2048,
                    "TYPE_WINDOW_CONTENT_CHANGED", "com.example",
                    "android.widget.FrameLayout", Collections.emptyList(), 7);
            event.snapshot(100 + i);
        }
        UiSnapshot base = snapshot(50, 5000, 4000, "after the history");
        UiServer server = UiServer.start(0, true,
                Collections.singletonList(UiFormat.JSON), 3, () -> base, ring);
        try (UiClient client = UiClient.connect(server.port(), 2000)) {
            UiWire.Message initial = client.read(2000);
            eq(50L, initial.header.revision, "history initial revision");
            long[] seen = new long[3];
            for (int i = 0; i < seen.length; i++) {
                seen[i] = client.read(2000).header.revision;
            }
            eq(103L, seen[0], "history first revision");
            eq(104L, seen[1], "history second revision");
            eq(105L, seen[2], "history third revision");
            note("history", "ok");
        } finally {
            server.close();
        }
    }

    /** The event queue is bounded: history past it drops the oldest and counts. */
    private static void eventQueue() throws Exception {
        UiServer.stop();
        UiEventRing ring = new UiEventRing();
        for (int i = 0; i < 200; i++) {
            UiEvent event = ring.append(2000 + i, 1000 + i, 2048,
                    "TYPE_WINDOW_CONTENT_CHANGED", "com.example",
                    "android.widget.FrameLayout", Collections.emptyList(), 7);
            event.snapshot(200 + i);
        }
        UiSnapshot base = snapshot(400, 9000, 8000, "history past the queue");
        UiServer server = UiServer.start(0, true,
                Collections.singletonList(UiFormat.JSON), 200, () -> base, ring);
        try (UiClient client = UiClient.connect(server.port(), 2000)) {
            eq(400L, client.read(2000).header.revision, "event queue initial revision");
            long oldest = Long.MAX_VALUE;
            for (int i = 0; i < UiServer.EVENT_QUEUE; i++) {
                UiWire.Message event = client.read(2000);
                oldest = Math.min(oldest, event.header.revision);
            }
            eq(200L + (200 - UiServer.EVENT_QUEUE), oldest,
                    "event queue kept the wrong end");
            check(server.dropped() >= 200 - UiServer.EVENT_QUEUE,
                    "the event queue did not count the records it dropped");
            note("event_dropped", server.dropped());
        } finally {
            server.close();
        }
    }

    /** A client that stops reading loses the middle and still gets the newest. */
    private static void slowClient() throws Exception {
        UiServer.stop();
        UiEventRing ring = new UiEventRing();
        AtomicReference<UiSnapshot> current = new AtomicReference<>(
                bigSnapshot(0, 64 * 1024));
        UiServer server = UiServer.start(0, false,
                Collections.singletonList(UiFormat.JSON), 0, current::get, ring);
        Socket slow = new Socket();
        slow.setReceiveBufferSize(4096);
        slow.connect(new java.net.InetSocketAddress("127.0.0.1", server.port()), 2000);
        try {
            long attachDeadline = System.currentTimeMillis() + 1000;
            while (server.clients() == 0 && System.currentTimeMillis() < attachDeadline) {
                Thread.sleep(10);
            }
            check(server.clients() > 0, "the slow client never attached");
            for (int revision = 1; revision <= 40; revision++) {
                UiSnapshot snapshot = bigSnapshot(revision, 64 * 1024);
                current.set(snapshot);
                server.publish(snapshot);
            }
            Thread.sleep(100);
            long dropped = server.dropped();
            check(dropped > 0, "a slow client dropped nothing");
            slow.setSoTimeout(1500);
            InputStream input = slow.getInputStream();
            long lastRevision = -1;
            for (int i = 0; i < 12; i++) {
                UiWire.Message message = UiWire.read(input);
                lastRevision = message.header.revision;
                if (lastRevision == 40) {
                    break;
                }
            }
            eq(40L, lastRevision, "a slow client did not end on the newest snapshot");
            note("slow_newest_revision", lastRevision);
            note("slow_dropped", dropped);
        } finally {
            slow.close();
            server.close();
        }
    }

    /** A client that never reads is disconnected after the write deadline. */
    private static void stalledClient() throws Exception {
        UiServer.stop();
        Logger logger = Logger.getLogger("io.github.mbanucu.screenstream.ui");
        List<String> logs = Collections.synchronizedList(new ArrayList<>());
        Handler handler = new Handler() {
            @Override
            public void publish(LogRecord record) {
                logs.add(record.getMessage());
            }

            @Override
            public void flush() {
            }

            @Override
            public void close() {
            }
        };
        logger.addHandler(handler);
        UiEventRing ring = new UiEventRing();
        AtomicReference<UiSnapshot> current = new AtomicReference<>(
                bigSnapshot(0, 16 * 1024 * 1024));
        UiServer server = UiServer.start(0, false,
                Collections.singletonList(UiFormat.JSON), 0, current::get, ring);
        Socket stalled = new Socket();
        stalled.setReceiveBufferSize(4096);
        stalled.connect(new java.net.InetSocketAddress("127.0.0.1", server.port()), 2000);
        try {
            long attachDeadline = System.currentTimeMillis() + 3000;
            while (server.clients() == 0 && System.currentTimeMillis() < attachDeadline) {
                Thread.sleep(10);
            }
            check(server.clients() > 0, "the stalled client never attached");
            // One more revision is enough: the initial frame already fills the
            // buffers, and this one replaces the pending mailbox.
            UiSnapshot second = bigSnapshot(1, 16 * 1024 * 1024);
            current.set(second);
            server.publish(second);
            long deadline = System.currentTimeMillis() + 6000;
            while (server.clients() > 0 && System.currentTimeMillis() < deadline) {
                Thread.sleep(25);
            }
            check(server.clients() == 0, "a stalled client was never disconnected");
            String line = "";
            synchronized (logs) {
                for (String message : logs) {
                    if (message != null && message.contains("stopped reading")) {
                        line = message;
                    }
                }
            }
            check(line.contains("dropped="), "the disconnect log has no drop count");
            note("stalled_disconnected", true);
            note("stalled_log", line);
        } finally {
            logger.removeHandler(handler);
            stalled.close();
            server.close();
        }
    }

    private static UiSnapshot snapshot(long revision, long deviceNs, long eventMs,
            String text) {
        UiNode title = UiNode.builder()
                .id("com.example:id/title")
                .cls("android.widget.TextView")
                .pkg("com.example")
                .text(text)
                .bounds(0, 0, 1080, 120)
                .build();
        UiNode root = UiNode.builder()
                .cls("android.widget.FrameLayout")
                .pkg("com.example")
                .bounds(0, 0, 1080, 2400)
                .add(title)
                .build();
        return new UiSnapshot(deviceNs, eventMs, revision,
                new int[] {1080, 2400}, 0, "com.example", "app", root);
    }

    private static UiSnapshot bigSnapshot(long revision, int characters) {
        StringBuilder text = new StringBuilder(characters);
        for (int i = 0; i < characters; i++) {
            text.append((char) ('a' + (i % 26)));
        }
        return snapshot(revision, 10_000_000L + revision, 9_000_000L + revision,
                revision + ":" + text);
    }

    private static void note(String key, Object value) {
        SUMMARY.add(key + "=" + String.valueOf(value).replace('\n', ' '));
    }

    private static void eq(long expected, long actual, String message) {
        if (expected != actual) {
            throw new AssertionError(message + ": expected " + expected + ", got " + actual);
        }
    }

    private static void eq(int expected, int actual, String message) {
        if (expected != actual) {
            throw new AssertionError(message + ": expected " + expected + ", got " + actual);
        }
    }

    private static void eq(String expected, String actual, String message) {
        if (expected == null ? actual != null : !expected.equals(actual)) {
            throw new AssertionError(message + ": expected [" + expected + "], got ["
                    + actual + "]");
        }
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }
}
