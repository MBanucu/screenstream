package io.github.mbanucu.screenstream.ui;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * One accessibility event, as the bounded record the UI stream carries.
 *
 * <p>The record is plain data and holds no view text or password content: the
 * callback copies the event's type, package, class, content-change mask, window
 * and clock values, never a node. That is what lets an event line be logged and
 * served without a redaction pass; a snapshot is the only place a tree appears.
 *
 * <p>The JSON spelling is the one {@code events.ndjson} and the live port will
 * use, so a file consumer and a socket consumer share a parser:
 *
 * <pre>
 * {"v":1,"n":42,"device_ns":97123456789012,"event_time_ms":97123456,
 *  "type":2048,"type_name":"TYPE_WINDOW_CONTENT_CHANGED",
 *  "package":"org.example","class":"android.widget.FrameLayout",
 *  "content_change_types":["CONTENT_CHANGE_TYPE_SUBTREE"],"window_id":7,
 *  "snapshot":41}
 * </pre>
 *
 * <p>{@link #snapshot} is the revision the read caused, or {@code 0} when the
 * event was coalesced into a later read. The JSON line renders that as
 * {@code null}, matching the wire shape.
 */
public final class UiEvent {

    /** The event record's version; additive fields bump nothing else. */
    public static final int VERSION = 1;

    /** {@code 1} for this shape. */
    public final int v = VERSION;
    /** Monotonic event number, newest larger; one per callback. */
    public final long n;
    /** {@code SystemClock.elapsedRealtimeNanos()} when the callback ran. */
    public final long device_ns;
    /** The accessibility event's {@code eventTime}, in {@code uptimeMillis}. */
    public final long event_time_ms;
    /** The platform's integer event type, such as {@code 2048}. */
    public final int type;
    /** The platform's name for {@link #type}, or {@code "TYPE_UNKNOWN"}. */
    public final String type_name;
    /** The package that sent the event. */
    public final String pkg;
    /** The event's class name, never a node's text. */
    public final String cls;
    /** Named content-change bits, in the order the constants are declared. */
    public final List<String> content_change_types;
    /** The accessibility window id, or -1 when the event has none. */
    public final int window_id;
    /** The revision this event caused, or 0 when it was coalesced. */
    private volatile long snapshot;

    UiEvent(long n, long device_ns, long event_time_ms, int type, String type_name,
            String pkg, String cls, List<String> content_change_types, int window_id,
            long snapshot) {
        this.n = n;
        this.device_ns = device_ns;
        this.event_time_ms = event_time_ms;
        this.type = type;
        this.type_name = clean(type_name);
        this.pkg = clean(pkg);
        this.cls = clean(cls);
        List<String> changes = new ArrayList<>();
        if (content_change_types != null) {
            for (String change : content_change_types) {
                if (change != null && !change.isEmpty()) {
                    changes.add(change);
                }
            }
        }
        this.content_change_types = Collections.unmodifiableList(changes);
        this.window_id = window_id;
        this.snapshot = snapshot;
    }

    /** The revision this event caused, or 0 when the burst was coalesced. */
    public long snapshot() {
        return snapshot;
    }

    /**
     * Records the revision the read this event scheduled produced.
     *
     * <p>Called on the worker after the read. An event that arrived while a read
     * was already pending is never assigned one; the later read belongs to the
     * event that scheduled it, and this one is coalesced.
     */
    public void snapshot(long revision) {
        if (revision > 0) {
            this.snapshot = revision;
        }
    }

    /** The event as one JSON line, with no trailing newline. */
    public String json() {
        StringBuilder json = new StringBuilder(320);
        json.append('{');
        field(json, "v", v, true);
        field(json, "n", n, false);
        field(json, "device_ns", device_ns, false);
        field(json, "event_time_ms", event_time_ms, false);
        field(json, "type", type, false);
        name(json, "type_name", false);
        JsonEncoder.string(json, type_name);
        name(json, "package", false);
        JsonEncoder.string(json, pkg);
        name(json, "class", false);
        JsonEncoder.string(json, cls);
        name(json, "content_change_types", false);
        json.append('[');
        for (int i = 0; i < content_change_types.size(); i++) {
            if (i > 0) {
                json.append(',');
            }
            JsonEncoder.string(json, content_change_types.get(i));
        }
        json.append(']');
        field(json, "window_id", window_id, false);
        name(json, "snapshot", false);
        if (snapshot == 0) {
            json.append("null");
        } else {
            json.append(snapshot);
        }
        json.append('}');
        return json.toString();
    }

    private static void field(StringBuilder json, String name, long value, boolean first) {
        name(json, name, first);
        json.append(value);
    }

    private static void name(StringBuilder json, String name, boolean first) {
        if (!first) {
            json.append(',');
        }
        JsonEncoder.string(json, name);
        json.append(':');
    }

    private static String clean(String value) {
        return value == null ? "" : value;
    }
}
