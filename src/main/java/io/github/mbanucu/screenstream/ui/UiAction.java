package io.github.mbanucu.screenstream.ui;

/**
 * One instruction's record, as {@code actions.jsonl} and the live port carry it.
 *
 * <p>Every instruction is stamped on the snapshot clock:
 * {@link #start_ns} and {@link #end_ns} are {@code elapsedRealtimeNanos()}, the
 * same clock as {@link UiSnapshot#device_ns}, so an action joins to the frames
 * and to a snapshot taken around it. {@link #kind} is the instruction's verb
 * ({@code tap}, {@code swipe}, {@code text}, {@code wait}, ...) and
 * {@link #detail} is the instruction as it was written, with
 * {@code " — failed"} appended when it stopped the run.
 *
 * <p>The line is one JSON object with exactly four keys, the issue's shape:
 *
 * <pre>
 * {"start_ns":97123456789012,"end_ns":97123456789062,"kind":"tap","detail":"tap 540 1200"}
 * </pre>
 *
 * <p>It is plain data so the recorder, the socket and a test share one
 * spelling.
 */
public final class UiAction {

    /** {@code elapsedRealtimeNanos()} when the instruction started. */
    public final long start_ns;
    /** {@code elapsedRealtimeNanos()} when it ended, failed or succeeded. */
    public final long end_ns;
    /** The instruction's verb, such as {@code tap} or {@code wait-quiet}. */
    public final String kind;
    /** The instruction as written, and why it stopped when it did. */
    public final String detail;

    public UiAction(long start_ns, long end_ns, String kind, String detail) {
        this.start_ns = start_ns;
        this.end_ns = Math.max(start_ns, end_ns);
        this.kind = kind == null ? "" : kind;
        this.detail = detail == null ? "" : detail;
    }

    /** The record as one JSON object, with no trailing newline. */
    public String json() {
        StringBuilder json = new StringBuilder(160).append('{');
        field(json, "start_ns", start_ns, true);
        field(json, "end_ns", end_ns, false);
        name(json, "kind", false);
        JsonEncoder.string(json, kind);
        name(json, "detail", false);
        JsonEncoder.string(json, detail);
        return json.append('}').toString();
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

    @Override
    public String toString() {
        return json();
    }
}
