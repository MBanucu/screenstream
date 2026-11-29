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

import io.github.mbanucu.control.Args;
import io.github.mbanucu.control.Reply;

/**
 * The one-shot UI methods and the live stream, as plain Java over a
 * {@link Source}.
 *
 * <p>{@code ui} reads one snapshot, encodes it, writes it atomically and replies
 * with the path; {@code ui_events} serves the bounded event ring; {@code
 * ui_status} is the cheap poll; {@code ui_start} and {@code ui_stop} own the
 * loopback stream. The Android provider only supplies the directories and the
 * live {@link Source}, which is what lets the tests here run on the build
 * machine with no phone.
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
    }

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

    /** One of {@code ui}, {@code ui_events}, {@code ui_status}, {@code ui_start}
     * or {@code ui_stop}, or null. */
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

        UiSnapshot snapshot = source.snapshot(scope);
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
        UiEventRing ring = source.ring();
        if (ring == null) {
            return Reply.keyValue(400, "state", "failed", "why", "no event ring");
        }
        try {
            UiServer.start(port, extras.booleanValue("events", true), formats, history,
                    source::current, ring);
        } catch (IOException failed) {
            return Reply.keyValue(400, "state", "failed", "why",
                    "could not listen on 127.0.0.1:" + port + ": "
                            + Reply.oneLine(failed.getMessage()));
        }
        return Reply.of(0, "state=ok\n" + statusBody());
    }

    /** Stops the stream; safe to call when it is already stopped. */
    private Reply stop() {
        if (!source.available()) {
            return Reply.keyValue(400, "state", "failed", "why", "accessibility off");
        }
        UiServer.stop();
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
        out.setLength(out.length() - 1);
        return out.toString();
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
