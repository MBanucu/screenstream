package io.github.mbanucu.screenstream.ui;

/**
 * Runs a parsed {@link UiSequence} against a {@link Driver}.
 *
 * <p>The loop is the capture app's: every instruction is executed in order and
 * stamped on the snapshot clock, a failed one stops the run, and the reply names
 * the instruction and says why. Selector instructions poll the screen every
 * {@value #LOOK_MS} ms or when an accessibility event arrives, whichever is
 * first; {@code tap-text} waits for the node's place to hold still across two
 * looks, because a menu that is still sliding moves the target before the tap
 * lands.
 *
 * <p>The driver is the only Android-shaped thing here: {@link UiService}
 * supplies real dispatch and reads, a test supplies a fake tree and clock. Look
 * reads are {@link Driver#probe()}, which does not publish a revision, so a wait
 * poll does not fill a recording; the one read at the end (or at the failure) is
 * {@link Driver#read()}, which does publish, so the reply's revision is a
 * snapshot a caller can pull.
 */
public final class UiSequenceRunner {

    /** How often a wait looks at the screen between accessibility events. */
    static final long LOOK_MS = 100;
    /** How long a tap is pressed; the capture app uses the same. */
    static final int TAP_MS = 50;
    /** The default swipe duration when the instruction leaves it out. */
    static final int DEFAULT_SWIPE_MS = 200;

    /** What the runner needs from the device; {@link UiService} implements it. */
    public interface Driver {
        /** Read now without publishing a revision; the wait poll. */
        UiSnapshot probe();

        /** Read now and publish, so the reply's revision names a real snapshot. */
        UiSnapshot read();

        /** The last published snapshot, or null before the first read. */
        UiSnapshot current();

        /** {@code SystemClock.elapsedRealtimeNanos()}: the snapshot clock. */
        long nowNs();

        /** {@code SystemClock.uptimeMillis()}: the clock deadlines use. */
        long nowMs();

        /** Serialised dispatch; null on success, else a one-line reason. */
        String tap(int x, int y);

        String swipe(int x1, int y1, int x2, int y2, int ms);

        /** Text into the focused editable field; null on success. */
        String typeText(String value);

        String back();

        String home();

        /** Sleep up to {@code ms}, or until an accessibility event arrives. */
        void await(long ms);

        /** Accessibility events seen since the service was bound. */
        long events();

        /** How long the screen has said nothing at all, in ms. */
        long stillMs();
    }

    /** Where one instruction's record goes: {@code actions.jsonl}. */
    public interface Recorder {
        void record(UiAction action);
    }

    private final Driver driver;
    private final Recorder recorder;

    public UiSequenceRunner(Driver driver, Recorder recorder) {
        if (driver == null) {
            throw new IllegalArgumentException("no driver");
        }
        this.driver = driver;
        this.recorder = recorder;
    }

    /** Runs every instruction, stopping at the first that fails. */
    public UiOutcome run(UiSequence sequence) {
        if (sequence == null) {
            return UiOutcome.refused("no sequence");
        }
        int attempted = 0;
        for (UiInstruction instruction : sequence.instructions()) {
            attempted++;
            long start = driver.nowNs();
            String why;
            try {
                why = exec(instruction);
            } catch (RuntimeException failed) {
                why = failed.getClass().getSimpleName()
                        + (failed.getMessage() == null ? "" : ": " + failed.getMessage());
            }
            long end = driver.nowNs();
            record(instruction, start, end, why != null);
            if (why != null) {
                return UiOutcome.failed(instruction.number, attempted, instruction.text(),
                        why, readNow());
            }
        }
        return UiOutcome.ok(attempted, readNow());
    }

    private void record(UiInstruction instruction, long start, long end, boolean failed) {
        if (recorder == null) {
            return;
        }
        try {
            recorder.record(new UiAction(start, end, instruction.verb,
                    instruction.text() + (failed ? " — failed" : "")));
        } catch (RuntimeException ignored) {
            // A log that cannot be written must not turn a dispatched gesture
            // into a failed instruction; the reply is the authoritative result.
        }
    }

    private UiSnapshot readNow() {
        try {
            return driver.read();
        } catch (RuntimeException failed) {
            return null;
        }
    }

    //
    // --- one instruction ---------------------------------------------------

    private String exec(UiInstruction step) {
        switch (step.verb) {
            case "tap": {
                String reason = point(step.intArg(0), step.intArg(1));
                return reason != null ? reason : driver.tap(step.intArg(0), step.intArg(1));
            }
            case "swipe": {
                int x1 = step.intArg(0);
                int y1 = step.intArg(1);
                int x2 = step.intArg(2);
                int y2 = step.intArg(3);
                int ms = step.arguments() > 4 ? step.intArg(4) : DEFAULT_SWIPE_MS;
                String reason = point(x1, y1);
                if (reason == null) {
                    reason = point(x2, y2);
                }
                return reason != null ? reason : driver.swipe(x1, y1, x2, y2, ms);
            }
            case "tap-id":
                return tapOn(UiSelector.of("id", step.arg(0)),
                        step.timeout(1, UiInstruction.DEFAULT_TAP_MS), false);
            case "tap-text":
                return tapOn(UiSelector.of("text", step.arg(0)),
                        step.timeout(1, UiInstruction.DEFAULT_TAP_MS), true);
            case "text":
                return driver.typeText(step.arg(0));
            case "back":
                return driver.back();
            case "home":
                return driver.home();
            case "wait":
                return waitFor(step.selector,
                        step.timeout(1, UiInstruction.DEFAULT_WAIT_MS));
            case "wait-gone":
                return waitGone(step.selector,
                        step.timeout(1, UiInstruction.DEFAULT_WAIT_MS));
            case "wait-change":
                return waitChange(step.timeout(0, UiInstruction.DEFAULT_WAIT_MS));
            case "wait-quiet":
                return waitQuiet(step.intArg(0),
                        step.timeout(1, UiInstruction.DEFAULT_WAIT_MS));
            case "expect":
                return expect(step.selector, true);
            case "expect-gone":
                return expect(step.selector, false);
            default:
                // The parser refuses an unknown verb, so this is unreachable
                // unless a new instruction was added without a runner branch.
                return "no runner for " + step.verb;
        }
    }

    /** The screen a coordinate has to land in; null when there is none. */
    private int[] screen() {
        UiSnapshot snapshot = driver.current();
        if (snapshot == null) {
            snapshot = readNow();
        }
        return snapshot == null ? null : snapshot.screen;
    }

    /** Null when the point is inside the screen, else the refusal sentence. */
    private String point(int x, int y) {
        int[] screen = screen();
        if (screen == null || screen.length != 2 || screen[0] <= 0 || screen[1] <= 0) {
            return "no readable screen to check the point against";
        }
        if (x < 0 || y < 0 || x >= screen[0] || y >= screen[1]) {
            return "(" + x + "," + y + ") is outside the screen bounds "
                    + screen[0] + "x" + screen[1];
        }
        return null;
    }

    //
    // --- looking at the screen --------------------------------------------

    /** The node a selector names now, from a look that is not recorded. */
    private UiNode find(UiSelector selector) {
        UiSnapshot snapshot = driver.probe();
        return snapshot == null ? null : selector.find(snapshot.root);
    }

    /** The centre of a node, or null when its bounds are empty. */
    private static int[] centre(UiNode node) {
        int left = node.bounds[0];
        int top = node.bounds[1];
        int right = node.bounds[2];
        int bottom = node.bounds[3];
        if (right <= left || bottom <= top) {
            return null;
        }
        return new int[] {(left + right) / 2, (top + bottom) / 2};
    }

    /**
     * Tap what a selector names, waiting for it to turn up.
     *
     * <p>A text can be on a menu that is still sliding in, so its place has to
     * hold still for two looks first; a tap at where the item was a moment ago
     * lands on whatever moved into it.
     */
    private String tapOn(UiSelector selector, int timeoutMs, boolean steady) {
        long deadline = driver.nowMs() + Math.max(1, timeoutMs);
        int[] seen = null;
        while (true) {
            UiSnapshot snapshot = driver.probe();
            UiNode node = snapshot == null ? null : selector.find(snapshot.root);
            int[] at = node == null ? null : centre(node);
            if (at != null) {
                int[] screen = snapshot.screen;
                if (screen == null || screen.length != 2
                        || at[0] < 0 || at[1] < 0
                        || at[0] >= screen[0] || at[1] >= screen[1]) {
                    return "the centre (" + at[0] + "," + at[1] + ") of " + selector.spec()
                            + " is outside the screen bounds "
                            + (screen == null || screen.length != 2
                                    ? "unknown" : screen[0] + "x" + screen[1]);
                }
                if (!steady || (seen != null && seen[0] == at[0] && seen[1] == at[1])) {
                    return driver.tap(at[0], at[1]);
                }
                seen = at;
            } else {
                seen = null;
            }
            long left = deadline - driver.nowMs();
            if (left <= 0) {
                return "nothing matched " + selector.spec() + " to tap after "
                        + timeoutMs + " ms";
            }
            driver.await(Math.min(left, LOOK_MS));
        }
    }

    /** Null as soon as the screen holds the selector; a timeout sentence otherwise. */
    private String waitFor(UiSelector selector, int timeoutMs) {
        long deadline = driver.nowMs() + Math.max(1, timeoutMs);
        while (true) {
            if (find(selector) != null) {
                return null;
            }
            long left = deadline - driver.nowMs();
            if (left <= 0) {
                return "the screen never held " + selector.spec() + " after "
                        + timeoutMs + " ms";
            }
            driver.await(Math.min(left, LOOK_MS));
        }
    }

    /** Null as soon as the screen no longer holds the selector. */
    private String waitGone(UiSelector selector, int timeoutMs) {
        long deadline = driver.nowMs() + Math.max(1, timeoutMs);
        while (true) {
            if (find(selector) == null) {
                return null;
            }
            long left = deadline - driver.nowMs();
            if (left <= 0) {
                return "the screen never let go of " + selector.spec() + " after "
                        + timeoutMs + " ms";
            }
            driver.await(Math.min(left, LOOK_MS));
        }
    }

    /** Null on the next accessibility event, or a timeout sentence. */
    private String waitChange(int timeoutMs) {
        long seen = driver.events();
        long deadline = driver.nowMs() + Math.max(1, timeoutMs);
        while (true) {
            long left = deadline - driver.nowMs();
            if (left <= 0) {
                return "the screen never changed within " + timeoutMs + " ms";
            }
            driver.await(Math.min(left, LOOK_MS));
            if (driver.events() != seen) {
                return null;
            }
        }
    }

    /**
     * Null once the screen has been still for {@code quietMs}, measured from
     * now (not from the last event before the tap, which would end at once).
     */
    private String waitQuiet(int quietMs, int timeoutMs) {
        long started = driver.nowMs();
        long deadline = started + Math.max(1, timeoutMs);
        while (true) {
            long since = Math.min(driver.stillMs(), driver.nowMs() - started);
            if (since >= quietMs) {
                return null;
            }
            long left = deadline - driver.nowMs();
            if (left <= 0) {
                return "the screen was not still for " + quietMs + " ms within "
                        + timeoutMs + " ms";
            }
            driver.await(Math.min(left, quietMs - since));
        }
    }

    /** One look: the selector must (or must not) be on the screen right now. */
    private String expect(UiSelector selector, boolean present) {
        boolean found = find(selector) != null;
        if (found == present) {
            return null;
        }
        return present
                ? "the screen does not hold " + selector.spec()
                : "the screen still holds " + selector.spec();
    }
}
