package io.github.mbanucu.screenstream.ui;

import android.accessibilityservice.AccessibilityService;
import android.accessibilityservice.AccessibilityServiceInfo;
import android.accessibilityservice.GestureDescription;
import android.graphics.Path;
import android.graphics.Rect;
import android.hardware.display.DisplayManager;
import android.os.Bundle;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.SystemClock;
import android.view.Display;
import android.view.accessibility.AccessibilityEvent;
import android.view.accessibility.AccessibilityNodeInfo;
import android.view.accessibility.AccessibilityWindowInfo;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.concurrent.atomic.AtomicLong;

/**
 * The accessibility side of the UI stream: events come in, one worker reads the
 * tree, and the app's latest screen becomes a {@link UiSnapshot}.
 *
 * <p>The callback is deliberately cheap. It copies the event time and returns;
 * {@code getRootInActiveWindow()}, which is slow and is what makes a naive
 * dumper hitch, is only called on the worker. A burst is coalesced: a read is
 * scheduled at most once per 100 ms, and every event that arrives while one is
 * pending is served by that read, because the read looks at the screen as it is
 * when it runs rather than at the state that caused it.
 *
 * <p>The service is declared by the library manifest and is never enabled by
 * code. It has no way to request its own grant; enabling is the system's
 * accessibility settings, or the documented secure-settings recipe. With it
 * disabled, the pixel stream, the control surface and the permissions are
 * exactly what they were.
 *
 * <p>The same service is the input half. {@code canPerformGestures} lets it
 * dispatch a tap or a swipe, and {@code getRootInActiveWindow()} gives the
 * focused field for text; both are behind the same grant and are not reachable
 * while the service is off. {@link GestureDriver} adapts them to the plain
 * {@link UiSequenceRunner} the control methods use.
 */
public final class UiService extends AccessibilityService {

    private static final String TAG = "ScreenStream";

    /** The quiet a burst of events needs before a read is worth doing. */
    private static final long QUIET_MS = 100;
    /** At most one read per this interval, so a storm cannot exceed 10 Hz. */
    private static final long MIN_INTERVAL_MS = 100;
    /** How long a tap is pressed, as the capture app does. */
    private static final int TAP_MS = 50;
    /**
     * How long past a gesture's own duration the platform is given to say it
     * finished. A gesture that misses this bound is reported, not retried.
     */
    private static final long GESTURE_SLACK_MS = 2000;

    /**
     * Serialises every dispatched gesture in the process: two strokes in flight
     * at once are one multi-touch gesture, so the next one waits for the
     * platform's word about the last.
     */
    private static final UiGestureGate GESTURES = new UiGestureGate();

    /** The enabled service, or null while the system is not handing it work. */
    private static volatile UiService instance;
    /** The last published snapshot; null while the service is not bound. */
    private static volatile UiSnapshot current;
    /** One clock for the process, so a re-bound service does not repeat a number. */
    private static final AtomicLong REVISIONS = new AtomicLong();

    private final Object readLock = new Object();
    private final Object scheduleLock = new Object();
    /** Wakes a wait as soon as an event arrives, not only on its next poll. */
    private final Object eventSignal = new Object();
    private long eventTicks;
    private HandlerThread worker;
    private Handler handler;
    private boolean readScheduled;
    private long lastReadAtMs;
    private long latestEventMs;
    /** Why the next scheduled read runs; the initial read is a start. */
    private UiTrigger nextTrigger = UiTrigger.CHANGE;
    /** The event whose callback scheduled the pending read, if any. */
    private UiEvent pendingEvent;

    private final Runnable readTask = new Runnable() {
        @Override
        public void run() {
            read();
        }
    };

    /** The bound service, or null. The library's public way in is {@link UI}. */
    static UiService bound() {
        return instance;
    }

    static UiSnapshot latest() {
        return current;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        worker = new HandlerThread("screenstream-ui");
        worker.start();
        handler = new Handler(worker.getLooper());
    }

    @Override
    public void onServiceConnected() {
        instance = this;
        // The manifest's XML is the contract; this makes the runtime match it even
        // if a consumer replaced or edited the resource.
        AccessibilityServiceInfo info = getServiceInfo();
        if (info != null) {
            info.eventTypes = AccessibilityEvent.TYPES_ALL_MASK;
            info.flags |= AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS
                    | AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS;
            info.notificationTimeout = 60;
            setServiceInfo(info);
        }
        // A snapshot as soon as the service is on, so a caller that asks before
        // the screen changes gets the screen rather than null.
        synchronized (scheduleLock) {
            latestEventMs = SystemClock.uptimeMillis();
            nextTrigger = UiTrigger.START;
            if (!readScheduled && handler != null) {
                readScheduled = true;
                handler.post(readTask);
            }
        }
    }

    @Override
    public void onAccessibilityEvent(AccessibilityEvent event) {
        if (event == null || handler == null) {
            return;
        }
        long eventMs = event.getEventTime();
        // The record copies event metadata only: no getRootInActiveWindow(), no
        // node, no text. A tree read is the worker's job and a burst is coalesced
        // into one, which is what keeps a scroll storm off this callback.
        int type = event.getEventType();
        UiEvent record = UI.events().append(
                SystemClock.elapsedRealtimeNanos(),
                eventMs,
                type,
                AccessibilityEvent.eventTypeToString(type),
                text(event.getPackageName()),
                text(event.getClassName()),
                contentChanges(event.getContentChangeTypes()),
                event.getWindowId());
        synchronized (eventSignal) {
            // A sequence wait polls at most every 100 ms; this is what lets it
            // react the moment the screen does instead.
            eventTicks++;
            eventSignal.notifyAll();
        }
        synchronized (scheduleLock) {
            latestEventMs = eventMs;
            if (readScheduled) {
                // The pending read will already see the newest screen. This
                // record keeps snapshot 0: it was coalesced into that read.
                return;
            }
            readScheduled = true;
            pendingEvent = record;
            nextTrigger = UiTrigger.CHANGE;
            long now = SystemClock.uptimeMillis();
            long at = Math.max(now + QUIET_MS, lastReadAtMs + MIN_INTERVAL_MS);
            handler.postAtTime(readTask, at);
        }
    }

    /** The event's content-change mask as the names the wire shape carries. */
    private static List<String> contentChanges(int types) {
        if (types == 0) {
            return Collections.emptyList();
        }
        List<String> names = new ArrayList<>();
        if ((types & AccessibilityEvent.CONTENT_CHANGE_TYPE_SUBTREE) != 0) {
            names.add("CONTENT_CHANGE_TYPE_SUBTREE");
        }
        if ((types & AccessibilityEvent.CONTENT_CHANGE_TYPE_TEXT) != 0) {
            names.add("CONTENT_CHANGE_TYPE_TEXT");
        }
        if ((types & AccessibilityEvent.CONTENT_CHANGE_TYPE_CONTENT_DESCRIPTION) != 0) {
            names.add("CONTENT_CHANGE_TYPE_CONTENT_DESCRIPTION");
        }
        if ((types & AccessibilityEvent.CONTENT_CHANGE_TYPE_PANE_TITLE) != 0) {
            names.add("CONTENT_CHANGE_TYPE_PANE_TITLE");
        }
        if ((types & AccessibilityEvent.CONTENT_CHANGE_TYPE_PANE_APPEARED) != 0) {
            names.add("CONTENT_CHANGE_TYPE_PANE_APPEARED");
        }
        if ((types & AccessibilityEvent.CONTENT_CHANGE_TYPE_PANE_DISAPPEARED) != 0) {
            names.add("CONTENT_CHANGE_TYPE_PANE_DISAPPEARED");
        }
        return names;
    }

    @Override
    public void onInterrupt() {
        // A read is one pass over a tree; there is nothing to interrupt.
    }

    @Override
    public void onDestroy() {
        // The stream is fed by this service; there is no producer left when it
        // goes away, so its port goes with it. The pixel capture is not touched.
        UiServer.stop();
        // No read can arrive after this, so the writer's files are closed while
        // the process is still alive; a pull then sees a complete index.
        UiRecorder.stopActive("accessibility off", UI.events());
        // The same lock a read holds, so a read that is already running either
        // finishes before this and is then cleared, or sees the disabled service.
        synchronized (readLock) {
            instance = null;
            current = null;
        }
        synchronized (scheduleLock) {
            pendingEvent = null;
            readScheduled = false;
        }
        if (handler != null) {
            handler.removeCallbacksAndMessages(null);
        }
        if (worker != null) {
            worker.quitSafely();
            worker = null;
        }
        handler = null;
        super.onDestroy();
    }

    /** The read the worker performs, and the one {@link UI#snapshot} performs. */
    UiSnapshot readNow(String window, boolean includeSystem, UiTrigger trigger) {
        return readAndPublish(SystemClock.uptimeMillis(), window, includeSystem, null,
                trigger);
    }

    /**
     * The read a sequence's poll performs: the tree as it is now, with no new
     * revision, no publish and no recording row.
     *
     * <p>A wait can look ten times a second; publishing those looks would fill
     * the index and the live port with revisions nobody asked for. The one read
     * at the end of a sequence does publish, so the reply's revision names a
     * snapshot a caller can pull.
     */
    UiSnapshot readProbe() {
        synchronized (readLock) {
            if (instance != this) {
                return null;
            }
            long deviceNs = SystemClock.elapsedRealtimeNanos();
            UiSnapshot previous = current;
            long eventMs = previous == null ? SystemClock.uptimeMillis()
                    : previous.event_time_ms;
            Tree tree = readTree("app", false);
            if (tree == null || instance != this) {
                return null;
            }
            return new UiSnapshot(deviceNs, eventMs, 0, tree.screen, tree.rotation,
                    tree.pkg, "app", tree.root);
        }
    }

    private void read() {
        long eventMs;
        UiEvent caused;
        UiTrigger trigger;
        synchronized (scheduleLock) {
            readScheduled = false;
            lastReadAtMs = SystemClock.uptimeMillis();
            eventMs = latestEventMs;
            caused = pendingEvent;
            pendingEvent = null;
            trigger = nextTrigger;
            nextTrigger = UiTrigger.CHANGE;
        }
        // readAndPublish assigns the revision before it publishes, so a
        // subscriber that asks the event ring from its callback sees the join.
        readAndPublish(eventMs, "app", false, caused, trigger);
    }

    private UiSnapshot readAndPublish(long eventMs, String window, boolean includeSystem,
            UiEvent caused, UiTrigger trigger) {
        UiSnapshot snapshot;
        synchronized (readLock) {
            // The clock that a frame's timestamp uses; read before the tree so the
            // snapshot is never newer than the screen it describes.
            long deviceNs = SystemClock.elapsedRealtimeNanos();
            Tree tree = readTree(window, includeSystem);
            if (tree == null || instance != this) {
                // The service may have been disabled while this read was running;
                // a disabled service must not resurrect a current snapshot.
                return null;
            }
            snapshot = new UiSnapshot(deviceNs, eventMs, REVISIONS.incrementAndGet(),
                    tree.screen, tree.rotation, tree.pkg, window, tree.root);
            current = snapshot;
            if (caused != null) {
                // The event that scheduled this read names the revision it
                // produced; later events in the same burst keep the coalesced 0.
                caused.snapshot(snapshot.revision);
            }
        }
        UI.publish(snapshot, trigger);
        return snapshot;
    }

    //
    // --- gestures ----------------------------------------------------------

    /** The driver a sequence runs against, or null when this service is not bound. */
    UiSequenceRunner.Driver gestureDriver() {
        return instance == this ? new GestureDriver() : null;
    }

    /** A tap at a point: press, hold for {@value #TAP_MS} ms, release. */
    String tap(int x, int y) {
        Path path = new Path();
        path.moveTo(x, y);
        return stroke(path, TAP_MS);
    }

    /** A straight drag from one point to another over {@code ms}. */
    String swipe(int x1, int y1, int x2, int y2, int ms) {
        Path path = new Path();
        path.moveTo(x1, y1);
        path.lineTo(x2, y2);
        return stroke(path, Math.max(1, ms));
    }

    /**
     * Dispatch one stroke and wait for the platform's result, serialised with
     * every other stroke in the process.
     *
     * <p>The gate never retries: a second dispatch after an unknown outcome is
     * a second tap. The bound is the stroke's own duration plus
     * {@value #GESTURE_SLACK_MS} ms.
     */
    private String stroke(Path path, int ms) {
        GestureDescription description;
        try {
            description = new GestureDescription.Builder()
                    .addStroke(new GestureDescription.StrokeDescription(path, 0, ms))
                    .build();
        } catch (RuntimeException refused) {
            return "the gesture could not be built ("
                    + refused.getClass().getSimpleName() + ")";
        }
        return GESTURES.run(callback -> dispatchGesture(description,
                new GestureResultCallback() {
                    @Override
                    public void onCompleted(GestureDescription gesture) {
                        callback.finished(true);
                    }

                    @Override
                    public void onCancelled(GestureDescription gesture) {
                        callback.finished(false);
                    }
                }, null), ms + GESTURE_SLACK_MS);
    }

    /**
     * Text into the field that has the input focus, the way a keyboard would:
     * an accessibility action replaces the whole value, so there is nothing to
     * clear first.
     *
     * <p>Deliberately not called {@code text}: {@link #text(CharSequence)} is
     * the read-side helper, and a gesture overload taking {@code String} would
     * win the {@code text(node.getViewIdResourceName())} call, dispatch an
     * accessibility action during a read and put this method's failure sentence
     * in the {@code id} field.
     */
    String typeText(String value) {
        Bundle args = new Bundle();
        args.putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE,
                value);
        // The focus can be a moment behind the dialog that was just tapped.
        for (int attempt = 0; attempt < 6; attempt++) {
            AccessibilityNodeInfo root = getRootInActiveWindow();
            AccessibilityNodeInfo field = root == null ? null
                    : root.findFocus(AccessibilityNodeInfo.FOCUS_INPUT);
            if (field != null && field.isEditable()
                    && field.performAction(AccessibilityNodeInfo.ACTION_SET_TEXT, args)) {
                return null;
            }
            SystemClock.sleep(80);
        }
        return "no editable field has the input focus";
    }

    String back() {
        return global(GLOBAL_ACTION_BACK, "back");
    }

    String home() {
        return global(GLOBAL_ACTION_HOME, "home");
    }

    private String global(int action, String name) {
        return performGlobalAction(action) ? null
                : "the phone would not take the " + name + " action";
    }

    /** How long the screen has said nothing, on the event clock. */
    long stillMs() {
        synchronized (scheduleLock) {
            return Math.max(0, SystemClock.uptimeMillis() - latestEventMs);
        }
    }

    /** Sleep up to {@code ms}, returning early when an event arrives. */
    void await(long ms) {
        long until = SystemClock.uptimeMillis() + Math.max(1, ms);
        synchronized (eventSignal) {
            long seen = eventTicks;
            while (eventTicks == seen) {
                long left = until - SystemClock.uptimeMillis();
                if (left <= 0) {
                    return;
                }
                try {
                    eventSignal.wait(left);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                    return;
                }
            }
        }
    }

    /** Events seen since the process started; the counter never wraps in a run. */
    long eventsSeen() {
        UiEvent newest = UI.events().newest();
        return newest == null ? 0 : newest.n;
    }

    /** The real device side of {@link UiSequenceRunner.Driver}. */
    private final class GestureDriver implements UiSequenceRunner.Driver {
        @Override
        public UiSnapshot probe() {
            return readProbe();
        }

        @Override
        public UiSnapshot read() {
            return readNow("app", false, UiTrigger.REQUEST);
        }

        @Override
        public UiSnapshot current() {
            return latest();
        }

        @Override
        public long nowNs() {
            return SystemClock.elapsedRealtimeNanos();
        }

        @Override
        public long nowMs() {
            return SystemClock.uptimeMillis();
        }

        @Override
        public String tap(int x, int y) {
            return UiService.this.tap(x, y);
        }

        @Override
        public String swipe(int x1, int y1, int x2, int y2, int ms) {
            return UiService.this.swipe(x1, y1, x2, y2, ms);
        }

        @Override
        public String typeText(String value) {
            return UiService.this.typeText(value);
        }

        @Override
        public String back() {
            return UiService.this.back();
        }

        @Override
        public String home() {
            return UiService.this.home();
        }

        @Override
        public void await(long ms) {
            UiService.this.await(ms);
        }

        @Override
        public long events() {
            return eventsSeen();
        }

        @Override
        public long stillMs() {
            return UiService.this.stillMs();
        }
    }

    //
    // --- reading -----------------------------------------------------------

    private Tree readTree(String window, boolean includeSystem) {
        List<WindowRoot> windows = windows();
        if (windows.isEmpty()) {
            return null;
        }
        List<WindowRoot> selected;
        if ("all".equals(window)) {
            selected = new ArrayList<>();
            for (WindowRoot entry : windows) {
                if (includeSystem || !systemWindow(entry.type)) {
                    selected.add(entry);
                }
            }
        } else {
            selected = appWindows(windows, includeSystem);
        }
        if (selected.isEmpty()) {
            return null;
        }

        int[] screen = screen();
        int rotation = rotation();
        String pkg = selected.get(0).pkg;
        List<UiNode> roots = new ArrayList<>(selected.size());
        for (WindowRoot entry : selected) {
            roots.add(node(entry.root));
        }
        UiNode root;
        if (roots.size() == 1) {
            root = roots.get(0);
        } else {
            // Several windows under one root, as uiautomator's own dumps do: a
            // consumer that looks a button up sees the dialog and the page behind
            // it in one document.
            root = UiNode.builder()
                    .cls("android.widget.FrameLayout")
                    .bounds(0, 0, screen[0], screen[1])
                    .children(roots)
                    .build();
        }
        return new Tree(root, pkg, screen, rotation);
    }

    /**
     * Every window the service can see, active first.
     *
     * <p>The framework has no separate status-bar and navigation-bar types: both
     * are {@code TYPE_SYSTEM}, as are the shade and the other system surfaces.
     * The scope, not this method, decides whether those are included.
     */
    private List<WindowRoot> windows() {
        List<WindowRoot> roots = new ArrayList<>();
        List<AccessibilityWindowInfo> all = getWindows();
        if (all != null) {
            for (AccessibilityWindowInfo window : all) {
                AccessibilityNodeInfo root = window.getRoot();
                if (root != null) {
                    roots.add(new WindowRoot(root, window.isActive(), window.getType(),
                            pkg(root)));
                }
            }
        }
        if (all == null || all.isEmpty()) {
            // getWindows() can be empty on an older framework or before the flag
            // takes effect; the active window is still worth a read.
            AccessibilityNodeInfo active = getRootInActiveWindow();
            if (active != null) {
                roots.add(new WindowRoot(active, true,
                        AccessibilityWindowInfo.TYPE_APPLICATION, pkg(active)));
            }
        }
        // Active first: the window with the focus is the screen a person is on.
        for (int i = 0; i < roots.size(); i++) {
            if (roots.get(i).active) {
                if (i > 0) {
                    roots.add(0, roots.remove(i));
                }
                break;
            }
        }
        return roots;
    }

    /**
     * The active app plus its own dialogs. A dialog is often a window of its own
     * but the same package, so filtering by package is what keeps the launcher
     * behind the app and the keyboard out of the dump.
     *
     * <p>A TYPE_APPLICATION window is preferred for "the app in front": the
     * status bar and the keyboard can be the active window without being what a
     * person means by the screen. The caller can still ask for system windows.
     */
    private static List<WindowRoot> appWindows(List<WindowRoot> windows, boolean includeSystem) {
        WindowRoot active = null;
        for (WindowRoot entry : windows) {
            if (entry.active && entry.type == AccessibilityWindowInfo.TYPE_APPLICATION) {
                active = entry;
                break;
            }
        }
        if (active == null) {
            for (WindowRoot entry : windows) {
                if (entry.type == AccessibilityWindowInfo.TYPE_APPLICATION) {
                    active = entry;
                    break;
                }
            }
        }
        if (active == null && includeSystem) {
            for (WindowRoot entry : windows) {
                if (entry.active) {
                    active = entry;
                    break;
                }
            }
            if (active == null) {
                active = windows.get(0);
            }
        }
        if (active == null) {
            return Collections.emptyList();
        }
        List<WindowRoot> selected = new ArrayList<>();
        for (WindowRoot entry : windows) {
            if (active.pkg.equals(entry.pkg)) {
                selected.add(entry);
            }
        }
        return selected;
    }

    private static boolean systemWindow(int type) {
        return type == AccessibilityWindowInfo.TYPE_SYSTEM;
    }

    private UiNode node(AccessibilityNodeInfo node) {
        if (node == null) {
            return null;
        }
        Rect rect = new Rect();
        node.getBoundsInScreen(rect);
        List<UiNode> children = new ArrayList<>();
        int count = node.getChildCount();
        for (int i = 0; i < count; i++) {
            AccessibilityNodeInfo child = node.getChild(i);
            // An off-screen child of a scroll view has no place in a dump: a
            // caller that found it by id and tapped its centre would tap the
            // wrong thing. uiautomator leaves it out, so this does too.
            if (child != null && child.isVisibleToUser()) {
                UiNode mapped = node(child);
                if (mapped != null) {
                    children.add(mapped);
                }
            }
        }
        return new UiNode(
                text(node.getViewIdResourceName()),
                text(node.getClassName()),
                text(node.getPackageName()),
                text(node.getText()),
                text(node.getContentDescription()),
                new int[] {rect.left, rect.top, rect.right, rect.bottom},
                node.isPassword(),
                node.isCheckable(),
                checked(node),
                node.isClickable(),
                node.isLongClickable(),
                node.isScrollable(),
                node.isFocusable(),
                node.isEnabled(),
                node.isSelected(),
                node.isFocused(),
                node.isEditable(),
                children);
    }

    // isChecked() is deprecated in API 36 in favour of a tri-state getChecked(),
    // but the dump keeps uiautomator's boolean and minSdk is 24.
    @SuppressWarnings("deprecation")
    private static boolean checked(AccessibilityNodeInfo node) {
        return node.isChecked();
    }

    /**
     * A node's {@code CharSequence} as the wire's string; null is empty.
     *
     * <p>This must stay the only {@code text} method in this class. Several
     * {@code AccessibilityNodeInfo} getters return {@code CharSequence}, but
     * {@code getViewIdResourceName()} returns {@code String}; a gesture method
     * {@code text(String)} beside this helper would win that call by overload
     * resolution. {@link #node(AccessibilityNodeInfo)} would then dispatch an
     * {@code ACTION_SET_TEXT} for every node and its id would be the gesture's
     * failure sentence instead of the resource id.
     */
    private static String text(CharSequence value) {
        return value == null ? "" : value.toString();
    }

    private static String pkg(AccessibilityNodeInfo node) {
        return text(node.getPackageName());
    }

    private int[] screen() {
        android.util.DisplayMetrics metrics = getResources().getDisplayMetrics();
        return new int[] {metrics.widthPixels, metrics.heightPixels};
    }

    private int rotation() {
        DisplayManager manager = (DisplayManager) getSystemService(DISPLAY_SERVICE);
        if (manager == null) {
            return 0;
        }
        Display display = manager.getDisplay(Display.DEFAULT_DISPLAY);
        return display == null ? 0 : display.getRotation();
    }

    private static final class WindowRoot {
        final AccessibilityNodeInfo root;
        final boolean active;
        final int type;
        final String pkg;

        WindowRoot(AccessibilityNodeInfo root, boolean active, int type, String pkg) {
            this.root = root;
            this.active = active;
            this.type = type;
            this.pkg = pkg;
        }
    }

    private static final class Tree {
        final UiNode root;
        final String pkg;
        final int[] screen;
        final int rotation;

        Tree(UiNode root, String pkg, int[] screen, int rotation) {
            this.root = root;
            this.pkg = pkg;
            this.screen = screen;
            this.rotation = rotation;
        }
    }
}
