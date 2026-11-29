package io.github.mbanucu.screenstream.ui;

/**
 * Serialises gestures and bounds each one.
 *
 * <p>Two strokes in flight at once are one multi-touch gesture, so the capture
 * app's load-bearing rule is that the next one waits for the phone's word about
 * the last. This gate is that rule as plain Java: {@link #run} holds one lock
 * for the whole dispatch-and-finish, so two callers (a sequence instruction and
 * a {@code ui_tap} from another thread) can never overlap, and the second waits
 * instead of becoming a second finger.
 *
 * <p>A gesture that does not finish within its bound is reported as a timeout,
 * never retried: a retry after an unknown outcome would tap twice. The same
 * sentence says the phone refused the dispatch and that the platform cancelled
 * it, because a caller needs a reason, not a stack trace.
 *
 * <p>There is no Android type here: {@link UiService} supplies the dispatch, a
 * test supplies a fake that completes, cancels, refuses or never answers.
 */
public final class UiGestureGate {

    /** What the platform says when the gesture is over, exactly once or never. */
    public interface Callback {
        void finished(boolean completed);
    }

    /** One gesture: dispatch it now and report through the callback. */
    public interface Stroke {
        /** True when the platform took it; false when it refused it. */
        boolean dispatch(Callback callback);
    }

    private final Object lock = new Object();

    /**
     * Dispatches one gesture and waits for its result, serialised with every
     * other gesture this gate has been asked to run.
     *
     * @param boundMs how long to wait for the platform's word; at least 1 ms
     * @return null when it completed, else a one-line reason for the reply
     */
    public String run(Stroke stroke, long boundMs) {
        if (stroke == null) {
            throw new IllegalArgumentException("no gesture to dispatch");
        }
        long bound = Math.max(1, boundMs);
        synchronized (lock) {
            Result result = new Result();
            boolean taken;
            try {
                taken = stroke.dispatch(result);
            } catch (RuntimeException failed) {
                return "the gesture could not be dispatched (" + failed.getClass().getSimpleName()
                        + ")";
            }
            if (!taken) {
                return "the phone would not take the gesture";
            }
            long deadline = System.nanoTime() + bound * 1_000_000L;
            synchronized (result) {
                while (!result.done) {
                    long left = deadline - System.nanoTime();
                    if (left <= 0) {
                        return "gesture timeout after " + bound + " ms";
                    }
                    try {
                        result.wait(Math.max(1, left / 1_000_000L));
                    } catch (InterruptedException interrupted) {
                        Thread.currentThread().interrupt();
                        return "the gesture was interrupted";
                    }
                }
                // A callback that arrives after the timeout only sets its own
                // result; the late news cannot complete the next gesture.
                return result.completed ? null : "the gesture was cancelled";
            }
        }
    }

    private static final class Result implements Callback {
        private boolean done;
        private boolean completed;

        @Override
        public void finished(boolean completed) {
            synchronized (this) {
                if (done) {
                    return;
                }
                this.done = true;
                this.completed = completed;
                notifyAll();
            }
        }
    }
}
