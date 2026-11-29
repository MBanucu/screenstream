package io.github.mbanucu.screenstream.ui;

/**
 * How a sequence, or one of its shortcuts, ended.
 *
 * <p>The code is the capture app's result code: {@code 0} for the end of the
 * script, {@code 1} for a step that failed, {@code 2} for a script that could
 * not be read or a sequence that was already running. The instruction that
 * stopped the run, or the one the parser rejected, is kept as it was written,
 * and a failed step carries the snapshot that was read when it failed: that
 * revision is the screen a caller can pull or compare against.
 *
 * <p>This is plain data so {@link UiMethods} can format a reply and a test can
 * assert one without a device.
 */
public final class UiOutcome {

    /** The end of the script. */
    public static final int OK = 0;
    /** An instruction failed; {@link #step} says which. */
    public static final int FAILED = 1;
    /** The script could not be read, a sequence was already running, or the
     * service is not enabled. */
    public static final int REFUSED = 2;

    public final int code;
    /** The 1-based instruction that failed or was rejected, or 0 where none did. */
    public final int step;
    /** How many instructions were attempted; for a refused script, how many it holds. */
    public final int steps;
    /** The instruction that failed or was rejected, or "" when none did. */
    public final String instruction;
    /** Why it stopped or was refused, or "" for the end of the script. */
    public final String why;
    /** The revision read at the end, or at the failure; 0 when none was read. */
    public final long revision;
    /** That snapshot's {@code device_ns}, or 0. */
    public final long device_ns;

    private UiOutcome(int code, int step, int steps, String instruction, String why,
            long revision, long device_ns) {
        this.code = code;
        this.step = step;
        this.steps = steps;
        this.instruction = instruction == null ? "" : instruction;
        this.why = why == null ? "" : why;
        this.revision = revision;
        this.device_ns = device_ns;
    }

    /** The script ran to its end; the snapshot is the one read after it. */
    public static UiOutcome ok(int steps, UiSnapshot snapshot) {
        return new UiOutcome(OK, 0, steps, "", "", revision(snapshot), deviceNs(snapshot));
    }

    /** An instruction failed; the snapshot is the screen at that moment. */
    public static UiOutcome failed(int step, int steps, String instruction, String why,
            UiSnapshot snapshot) {
        return new UiOutcome(FAILED, step, steps, instruction, why,
                revision(snapshot), deviceNs(snapshot));
    }

    /** The script could not be read; no instruction ran. */
    public static UiOutcome refused(String why) {
        return new UiOutcome(REFUSED, 0, 0, "", why, 0, 0);
    }

    /**
     * The parser rejected an instruction; {@code step} names it and
     * {@code steps} is how many the script holds, because nothing ran.
     */
    public static UiOutcome refused(int step, int steps, String instruction, String why) {
        return new UiOutcome(REFUSED, step, steps, instruction, why, 0, 0);
    }

    /** A sequence is already running; this one did not start. */
    public static UiOutcome busy() {
        return new UiOutcome(REFUSED, 0, 0, "", "a sequence is already running", 0, 0);
    }

    /** The service is not enabled, so nothing can be dispatched. */
    public static UiOutcome unavailable(String why) {
        return new UiOutcome(REFUSED, 0, 0, "", why, 0, 0);
    }

    public boolean ok() {
        return code == OK;
    }

    private static long revision(UiSnapshot snapshot) {
        return snapshot == null ? 0 : snapshot.revision;
    }

    private static long deviceNs(UiSnapshot snapshot) {
        return snapshot == null ? 0 : snapshot.device_ns;
    }
}
