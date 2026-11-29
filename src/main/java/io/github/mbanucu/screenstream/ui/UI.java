package io.github.mbanucu.screenstream.ui;

import android.util.Log;

import java.util.concurrent.CopyOnWriteArrayList;

/**
 * The library's UI-stream API.
 *
 * <p>The service is the source, and this is the only surface a library caller
 * needs: whether it is on, the latest screen, a synchronous read for a caller
 * already on a worker thread, the three encoders, the bounded event ring, and a
 * subscription for the live stream that #33 builds on. {@link UiRecorder} is
 * fed from the same publish, so a recording sees exactly the revisions a live
 * subscriber does.
 *
 * <p>Nothing here enables the accessibility service or asks for a permission. A
 * person enables it in the system's accessibility settings; with it off,
 * {@link #available()} is false, {@link #current()} is null and the pixel
 * stream is unchanged.
 */
public final class UI {

    private static final String TAG = "ScreenStream";

    /** Called on the service's worker thread after every new revision. */
    public interface Listener {
        void onSnapshot(UiSnapshot snapshot);
    }

    private static final CopyOnWriteArrayList<Listener> LISTENERS =
            new CopyOnWriteArrayList<>();

    /** The bounded event history; the one-shot methods and #33 share it. */
    private static final UiEventRing EVENTS = new UiEventRing();

    private UI() {
    }

    /** Whether the accessibility service is enabled and bound. */
    public static boolean available() {
        return UiService.bound() != null;
    }

    /** The latest snapshot, or null while the service is off. */
    public static UiSnapshot current() {
        return UiService.latest();
    }

    /**
     * The bounded ring of accessibility events, newest last.
     *
     * <p>The callback appends here and the service assigns the read's revision
     * after it runs; this is the same history {@code ui_events} serves and the
     * live stream will replay. The ring survives the service being disabled for
     * the life of the process; {@link #available()} is what says no new events
     * are arriving.
     */
    public static UiEventRing events() {
        return EVENTS;
    }

    /**
     * Read now, synchronously, with the default {@code app} window scope.
     *
     * <p>This is for a caller that is already on a worker thread: it reads the
     * accessibility tree on the calling thread. It returns null when the service
     * is not enabled.
     */
    public static UiSnapshot snapshot() {
        return snapshot("app", false);
    }

    /** {@link #snapshot()} with an explicit {@code app} or {@code all} scope. */
    public static UiSnapshot snapshot(String window) {
        return snapshot(window, false);
    }

    /**
     * Read now with an explicit {@code app} or {@code all} scope.
     *
     * <p>{@code app} is the active window's package plus that package's dialogs;
     * {@code all} is every window the service can see. The status and navigation
     * bars stay out of both unless {@code includeSystem}, as do other apps' windows
     * in {@code app} scope.
     */
    public static UiSnapshot snapshot(String window, boolean includeSystem) {
        return snapshot(window, includeSystem, UiTrigger.REQUEST);
    }

    /**
     * Read now and say what caused it.
     *
     * <p>The trigger is the {@code trigger} column when a recording is on:
     * {@link UiTrigger#REQUEST} for the {@code ui} one-shot method and
     * {@link UiTrigger#CLOCK} for a caller's clock marker. A library caller that
     * simply reads the screen should use {@link #snapshot()}; the recorder treats
     * that as a request.
     */
    public static UiSnapshot snapshot(String window, UiTrigger trigger) {
        return snapshot(window, false, trigger);
    }

    /** {@link #snapshot(String, UiTrigger)} with an explicit system-window flag. */
    public static UiSnapshot snapshot(String window, boolean includeSystem,
            UiTrigger trigger) {
        UiService service = UiService.bound();
        if (service == null) {
            return null;
        }
        String scope = "all".equalsIgnoreCase(window == null ? "" : window.trim())
                ? "all"
                : "app";
        return service.readNow(scope, includeSystem,
                trigger == null ? UiTrigger.REQUEST : trigger);
    }

    /**
     * One of the three encodings of one snapshot.
     *
     * <p>All three are rendered from the same model, so a caller that encodes a
     * snapshot twice sees the same revision and the same tree.
     */
    public static String encode(UiSnapshot snapshot, UiFormat format) {
        if (snapshot == null) {
            throw new IllegalArgumentException("no snapshot to encode");
        }
        if (format == null) {
            throw new IllegalArgumentException("no format to encode");
        }
        return UiEncoders.encode(snapshot, format);
    }

    /**
     * The gesture driver, or null while the service is off.
     *
     * <p>This is the input half of the same accessibility grant: it can dispatch
     * only because the service is enabled, it never enables it, and a caller
     * that has the read side has this one too. {@link UiMethods} is what turns
     * the driver into {@code ui_tap}, {@code ui_swipe} and {@code ui_sequence}.
     */
    public static UiSequenceRunner.Driver gestures() {
        UiService service = UiService.bound();
        return service == null ? null : service.gestureDriver();
    }

    /**
     * Receive every new revision on the service's worker thread.
     *
     * <p>A listener that blocks delays the producer, so a consumer that cannot
     * keep up should keep the latest snapshot and return: the contract is latest
     * wins, not a queue. An exception from one listener does not stop the others.
     */
    public static void subscribe(Listener listener) {
        if (listener != null) {
            LISTENERS.addIfAbsent(listener);
        }
    }

    /** Stop receiving new revisions. */
    public static void unsubscribe(Listener listener) {
        LISTENERS.remove(listener);
    }

    static void publish(UiSnapshot snapshot) {
        publish(snapshot, UiTrigger.CHANGE);
    }

    static void publish(UiSnapshot snapshot, UiTrigger trigger) {
        // The live socket gets the same revision and the same bytes the library
        // listeners do; this only enqueues, so the accessibility worker never
        // writes a socket or a file.
        UiServer.publishActive(snapshot);
        UiRecorder.recordActive(snapshot, trigger, EVENTS);
        for (Listener listener : LISTENERS) {
            try {
                listener.onSnapshot(snapshot);
            } catch (Throwable failed) {
                // A subscriber is not allowed to take the service down. Only its
                // type is logged: an exception message could quote the screen.
                Log.w(TAG, "ui: a subscriber failed (" + failed.getClass().getName() + ")");
            }
        }
    }
}
