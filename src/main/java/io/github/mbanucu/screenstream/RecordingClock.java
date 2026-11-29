package io.github.mbanucu.screenstream;

/**
 * The clock of one H.264 track: file zero is the first frame the encoder took.
 *
 * <p>A recording is fed the stream's own device timestamps, and the file starts
 * at its first encoded frame rather than at zero on the device clock. This keeps
 * that shift in one place: {@link #baseFor(long)} returns the presentation time
 * to queue for one frame, {@link #wrote(long)} counts the sample the muxer
 * actually accepted, and {@link #baseUs()} is the device time the file's zero
 * maps to - or -1 until a frame has been taken.
 *
 * <p>Only the recorder's worker calls the two mutators; the getters are read
 * from the control and status threads, so the values are volatile. This is
 * plain {@code java.*} on purpose: the bookkeeping is testable without a codec.
 */
final class RecordingClock {

    private volatile long baseUs = -1;
    private volatile long frames;
    private volatile long lastUs;

    /**
     * Returns the presentation time for one frame on the device clock.
     *
     * <p>The first call fixes file zero; later ones shift by it. A timestamp
     * that goes backwards is clamped to zero rather than giving the muxer a
     * negative PTS.
     */
    long baseFor(long timestampNs) {
        long us = timestampNs / 1000;
        if (baseUs < 0) {
            baseUs = us;
        }
        return Math.max(0, us - baseUs);
    }

    /** Counts one sample written to the muxer and remembers its file time. */
    void wrote(long presentationTimeUs) {
        frames++;
        lastUs = presentationTimeUs;
    }

    /** The device time of the file's zero, or -1 before the first frame is taken. */
    long baseUs() {
        return baseUs;
    }

    /** Samples written to the file so far. */
    long frames() {
        return frames;
    }

    /** The file's length so far, from the last sample written. */
    long milliseconds() {
        return lastUs / 1000;
    }
}
