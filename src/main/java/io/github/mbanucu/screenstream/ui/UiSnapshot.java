package io.github.mbanucu.screenstream.ui;

/**
 * The screen at one instant, as one tree and one revision.
 *
 * <p>{@link #device_ns} is {@code SystemClock.elapsedRealtimeNanos()} at the
 * instant the tree was read: the same clock as {@code Image.getTimestamp()} and
 * the pixel stream. {@link #event_time_ms} is the accessibility event's
 * {@code eventTime}, which is {@code uptimeMillis} and stops while the phone
 * deep-sleeps. A consumer looking for the frame that matches this snapshot uses
 * {@code device_ns}, never the event time.
 *
 * <p>The field names are the JSON wire names on purpose: there is one spelling
 * for a quantity, whether Java, JSON or a header is carrying it.
 */
public final class UiSnapshot {

    /** {@code SystemClock.elapsedRealtimeNanos()} at the read. */
    public final long device_ns;
    /** The event's {@code uptimeMillis}, or the read time for a manual snapshot. */
    public final long event_time_ms;
    /** Monotonic per process; one number for one read. */
    public final long revision;
    /** Display size as {@code [width, height]} in pixels. */
    public final int[] screen;
    /** {@code Surface.ROTATION_0} (0), 90 (1), 180 (2) or 270 (3). */
    public final int rotation;
    /** The foreground package, or {@code ""} when no window was readable. */
    public final String pkg;
    /** {@code "app"} or {@code "all"}: the windows this snapshot covers. */
    public final String window;
    /** The combined root; several windows are wrapped in one synthetic node. */
    public final UiNode root;

    public UiSnapshot(long device_ns, long event_time_ms, long revision, int[] screen,
            int rotation, String pkg, String window, UiNode root) {
        this.device_ns = device_ns;
        this.event_time_ms = event_time_ms;
        this.revision = revision;
        this.screen = screen == null ? new int[] {0, 0} : screen.clone();
        if (this.screen.length != 2) {
            throw new IllegalArgumentException("screen must be [width, height]");
        }
        this.rotation = rotation;
        this.pkg = pkg == null ? "" : pkg;
        this.window = window == null ? "app" : window;
        this.root = root;
    }
}
