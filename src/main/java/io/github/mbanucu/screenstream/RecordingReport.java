package io.github.mbanucu.screenstream;

/**
 * The recording fields a status or control reply carries.
 *
 * <p>{@code recording_from_ns} is only meaningful once the file has a frame:
 * before that there is no file zero to report. A running recording therefore
 * answers {@code recording_from_ns=-} with
 * {@code recording_from_ns_state=unknown} until the first sample is written,
 * rather than the old {@code 0}, which looked like a real base on the device
 * clock. A finalised recording with frames answers a positive device timestamp
 * and {@code known}; {@code none} means no recording has run at all.
 *
 * <p>This is plain {@code java.*} so the reply shape can be tested without a
 * service, a codec or a device.
 */
final class RecordingReport {

    static final String STATE_KNOWN = "known";
    static final String STATE_UNKNOWN = "unknown";
    static final String STATE_NONE = "none";

    private RecordingReport() {
    }

    /**
     * The device time in nanoseconds of the file's zero, or -1 when there is none.
     *
     * <p>A base of zero is not a useful device timestamp and would make the
     * reply say {@code recording_from_ns=0} for a file that has frames, so it is
     * treated like an unknown base.
     */
    static long baseNs(long baseUs, long frames) {
        return baseUs <= 0 || frames <= 0 ? -1 : baseUs * 1000;
    }

    /**
     * Appends the recording block to a reply.
     *
     * @param file         the file being written, or null when there is none
     * @param frames       samples written to it, or to the last one
     * @param ms           its length so far
     * @param baseUs       the raw base from {@link RecordingClock}, -1 if unknown
     * @param recording    whether one is being written now
     * @param anyRecording whether any recording has run, including a finished one
     */
    static void append(StringBuilder out, String file, long frames, long ms,
                       long baseUs, boolean recording, boolean anyRecording) {
        out.append("recording=").append(file == null ? "-" : file).append('\n');
        out.append("recorded_frames=").append(frames).append('\n');
        out.append("recorded_ms=").append(ms).append('\n');
        if (!recording && !anyRecording) {
            // No recording has run. The historical zero stays for callers that
            // read this field unconditionally; the state says it is not a base.
            out.append("recording_from_ns=0\n");
            out.append("recording_from_ns_state=").append(STATE_NONE).append('\n');
            return;
        }
        long base = baseNs(baseUs, frames);
        out.append("recording_from_ns=")
                .append(base < 0 ? "-" : String.valueOf(base)).append('\n');
        out.append("recording_from_ns_state=")
                .append(base < 0 ? STATE_UNKNOWN : STATE_KNOWN).append('\n');
    }
}
