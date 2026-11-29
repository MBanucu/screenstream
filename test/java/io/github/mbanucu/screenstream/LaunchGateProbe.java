package io.github.mbanucu.screenstream;

/**
 * The Java half of {@code test/test_control_launch.py}.
 *
 * <p>Drives {@link LaunchGate} with an explicit clock, so the fail-fast bound,
 * the reset between starts and the older-API fallback are checked without a
 * phone. The reply strings the control surface appends are checked here too, so
 * a renamed reason fails on the build machine rather than on a device.
 *
 * <p>Usage: {@code java ... LaunchGateProbe}.
 */
public final class LaunchGateProbe {

    private LaunchGateProbe() {
    }

    public static void main(String[] args) {
        // --- a start that never resumes is blocked only after the bound -------
        LaunchGate.begin();
        LaunchGate.opened(1_000);
        check(!LaunchGate.blocked(1_000, LaunchGate.BOUND_MS),
                "a launch was called blocked the moment it opened");
        check(!LaunchGate.blocked(1_000 + LaunchGate.BOUND_MS - 1, LaunchGate.BOUND_MS),
                "a launch was called blocked just before the bound");
        check(LaunchGate.blocked(1_000 + LaunchGate.BOUND_MS, LaunchGate.BOUND_MS),
                "a launch that never resumed was not blocked at the bound");
        check(!LaunchGate.hasResumed(), "a blocked launch claims the activity resumed");

        // --- a resumed activity is never blocked, however long the wait ------
        LaunchGate.begin();
        LaunchGate.opened(5_000);
        LaunchGate.resumed();
        check(LaunchGate.hasResumed(), "a resume was not recorded");
        check(!LaunchGate.blocked(5_000 + 10 * LaunchGate.BOUND_MS, LaunchGate.BOUND_MS),
                "a resumed launch was called blocked");

        // --- a resume before startActivity returned still counts -------------
        LaunchGate.begin();
        LaunchGate.resumed();
        LaunchGate.opened(2_000);
        check(!LaunchGate.blocked(2_000 + LaunchGate.BOUND_MS, LaunchGate.BOUND_MS),
                "a resume that preceded the opened mark was lost");

        // --- a previous launch's resume does not leak into the next one ------
        LaunchGate.begin();
        LaunchGate.opened(0);
        LaunchGate.resumed();
        LaunchGate.begin();
        LaunchGate.opened(0);
        check(!LaunchGate.hasResumed(), "begin did not clear the previous resume");
        check(LaunchGate.blocked(LaunchGate.BOUND_MS, LaunchGate.BOUND_MS),
                "the new launch reused the previous resume");

        // --- no watch, or an ended watch, keeps the timeout fallback ---------
        LaunchGate.end();
        check(!LaunchGate.blocked(Long.MAX_VALUE / 2, 1),
                "an ended watch still claims a blocked launch");
        LaunchGate.begin();
        LaunchGate.opened(0);
        LaunchGate.end();
        check(!LaunchGate.blocked(Long.MAX_VALUE / 2, 1),
                "a resume after end changed a finished start");

        // --- the bound is capped by the caller's own timeout -----------------
        check(LaunchGate.BOUND_MS == 5_000, "the launch bound moved: " + LaunchGate.BOUND_MS);
        check(LaunchGate.bound(20_000) == LaunchGate.BOUND_MS,
                "a 20 s consent timeout did not keep the short launch bound");
        check(LaunchGate.bound(2_000) == 2_000,
                "a 2 s timeout got a longer launch bound");
        check(LaunchGate.ENFORCED_FROM_SDK == 29,
                "the launch bound was applied on an API that does not block launches");

        // --- the reply vocabulary the provider appends -----------------------
        check("launch_blocked".equals(LaunchGate.LAUNCH_BLOCKED),
                "the reason is not launch_blocked: " + LaunchGate.LAUNCH_BLOCKED);
        String why = LaunchGate.why(LaunchGate.BOUND_MS);
        check(why.startsWith("the consent activity did not resume within 5000 ms"),
                "the why does not name the bound: " + why);
        check(why.indexOf("never reached the projection dialog") >= 0,
                "the why does not name the missing phase: " + why);
        check(LaunchGate.detail().indexOf("visible app") >= 0,
                "the detail does not state the foreground requirement");
        check(LaunchGate.detail().indexOf("am start") >= 0,
                "the detail does not name the explicit route");
        check(LaunchGate.command("io.github.mbanucu.screenstream.app").equals(
                        "adb shell am start -n io.github.mbanucu.screenstream.app/"
                                + "io.github.mbanucu.screenstream.ScreenStreamActivity"),
                "the command is not the documented am start line");

        System.out.println("launch_bound_ms=" + LaunchGate.BOUND_MS);
        System.out.println("enforced_from_sdk=" + LaunchGate.ENFORCED_FROM_SDK);
        System.out.println("reason=" + LaunchGate.LAUNCH_BLOCKED);
        System.out.println("why=" + why);
        System.out.println("launch gate checked");
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }
}
