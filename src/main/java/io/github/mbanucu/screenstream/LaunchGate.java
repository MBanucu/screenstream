package io.github.mbanucu.screenstream;

/**
 * Watches the one consent-activity launch a control {@code start} makes.
 *
 * <p>{@code Context.startActivity} says only that the request was handed to the
 * platform. On Android 10 and later the platform may drop a background activity
 * launch without telling the caller: logcat says {@code Background activity
 * launch blocked}, {@code startActivity} still returns normally, and no window is
 * ever created. The projection dialog was never shown, so the old answer - a
 * grant that was not answered - names the wrong phase.
 *
 * <p>{@link ScreenStreamActivity#onResume} reports here. A launch that resumes
 * before the bound reached the consent phase, and {@code start} keeps waiting for
 * the dialog or the first frame with its existing timeout. A launch that never
 * resumes is named by {@link #LAUNCH_BLOCKED} instead of manufacturing a dialog
 * that never existed.
 *
 * <p>This class is plain Java, with the clock passed in, so the state machine and
 * its bound are tested on the build machine rather than only on a phone. The
 * bound applies from API 29, where background activity launches began to be
 * blocked; older releases keep the full-timeout {@code reason=dialog} fallback,
 * because there the launch is not the expected cause.
 */
final class LaunchGate {

    /** The consent activity has this long to resume before the launch is called blocked. */
    static final long BOUND_MS = 5_000;

    /** The reply's reason when the activity never reached the consent dialog. */
    static final String LAUNCH_BLOCKED = "launch_blocked";

    /** The first API level whose platform blocks background activity launches. */
    static final int ENFORCED_FROM_SDK = 29;

    private static final String ACTIVITY = "io.github.mbanucu.screenstream.ScreenStreamActivity";

    private static volatile boolean watching;
    private static volatile boolean resumed;
    /** When {@code startActivity} returned, or -1 before it did. */
    private static volatile long openedAtMs = -1;

    private LaunchGate() {
    }

    /** Starts watching a fresh launch; a previous launch's resume does not count. */
    static void begin() {
        resumed = false;
        openedAtMs = -1;
        watching = true;
    }

    /** {@code startActivity} returned at {@code nowMs}; the bound starts here. */
    static void opened(long nowMs) {
        if (watching) {
            openedAtMs = nowMs;
        }
    }

    /** Called from {@link ScreenStreamActivity#onResume}, including an explicit adb launch. */
    static void resumed() {
        if (watching) {
            resumed = true;
        }
    }

    static boolean hasResumed() {
        return resumed;
    }

    /**
     * True when the watched launch has not resumed within {@code boundMs}.
     *
     * <p>Requires {@link #begin()} and {@link #opened(long)}: the bound is measured
     * from the return of {@code startActivity}, not from the call that built the
     * intent. No watch, or a resumed activity, is never blocked.
     */
    static boolean blocked(long nowMs, long boundMs) {
        return watching && !resumed && openedAtMs >= 0 && nowMs - openedAtMs >= boundMs;
    }

    /** The launch bound for one start: well under the consent timeout, never over it. */
    static long bound(long timeoutMs) {
        return Math.min(BOUND_MS, timeoutMs);
    }

    /** Stops watching; a resumed callback after the reply is ignored. */
    static void end() {
        watching = false;
    }

    /** Why a start that never resumed failed, naming the phase rather than a dialog. */
    static String why(long boundMs) {
        return "the consent activity did not resume within " + boundMs
                + " ms; this start never reached the projection dialog";
    }

    /** The foreground requirement, and the explicit route that does not need one. */
    static String detail() {
        return "start needs a visible app; on Android 10+ a provider call may not launch "
                + "the consent activity from the background, so launch it explicitly with am start";
    }

    /** The explicit launch an adb harness can use instead of the background start. */
    static String command(String packageName) {
        return "adb shell am start -n " + packageName + "/" + ACTIVITY;
    }
}
