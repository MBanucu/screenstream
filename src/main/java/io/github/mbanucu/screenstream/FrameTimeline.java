package io.github.mbanucu.screenstream;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;

/**
 * One row per frame the recorder wrote, and the device clock's reading for it.
 *
 * <p>The MP4 says a frame's position in ticks of its own timescale, and the
 * status reply says what the file's zero is on the device clock. Neither is a
 * frame-by-frame mapping without knowing the timescale and reading the
 * container. This is that mapping written beside the recording: a row for every
 * sample, with the file's own time in milliseconds and the device time it came
 * from, so a test can ask "which picture was on screen at {@code device_ns}"
 * with a lookup instead of {@code ffprobe}.
 *
 * <p>{@link #TIMESCALE} is the MP4 video timescale the muxer uses for this
 * track. It is written in the header as well, because a consumer that compares
 * this file with the MP4's own PTS needs it; the rows themselves are already in
 * milliseconds and nanoseconds, so nothing has to apply it.
 *
 * <p>{@code recording_from_ns} is the first row's {@code device_ns}: the device
 * clock's reading for the file's zero. The rows count from it, which is the same
 * shift {@link RecordingClock} applies. A recording with no frames has no
 * timeline, and {@link #write(File)} writes nothing rather than a header that
 * claims a base it does not have.
 *
 * <p>The sidecar is written once, at finalisation: to {@code
 * screen-....frames.csv} beside {@code screen-....mp4}, through a temporary file
 * in the same directory and a rename, so a reader never sees half a timeline.
 * This is plain {@code java.io} rather than {@code java.nio.file} because the
 * app's minimum API still has to run without the latter.
 */
final class FrameTimeline {

    /** The MP4 video timescale, in ticks per second: what the muxer writes. */
    static final int TIMESCALE = 90_000;

    /** The column line a consumer can find; comment lines start with {@code #}. */
    static final String COLUMNS = "number,pts_ms,device_ns";

    private static final String COMMENT = "# ";

    /** The rows, less the header; the row number is the frame count. */
    private final StringBuilder rows = new StringBuilder();
    private long frames;
    private long baseNs = -1;

    /**
     * Adds one written sample.
     *
     * @param ptsUs  its presentation time in the file, microseconds from zero
     * @param baseNs the device clock's reading for the file's zero
     */
    void record(long ptsUs, long baseNs) {
        if (frames == 0) {
            this.baseNs = baseNs;
        }
        long deviceNs = baseNs + ptsUs * 1000L;
        rows.append(frames).append(',')
                .append(ptsUs / 1000).append(',')
                .append(deviceNs).append('\n');
        frames++;
    }

    /** Samples recorded so far. */
    long frames() {
        return frames;
    }

    /** The device time of the file's zero, or -1 when there is no frame. */
    long baseNs() {
        return frames == 0 ? -1 : baseNs;
    }

    /**
     * The sidecar's path for a recording: its name with {@code .mp4} replaced by
     * {@code .frames.csv}, so {@code screen-20260101-120000.mp4} becomes
     * {@code screen-20260101-120000.frames.csv}.
     */
    static File sidecarFor(File recording) {
        String name = recording.getName();
        String withoutExtension = name.endsWith(".mp4")
                ? name.substring(0, name.length() - ".mp4".length())
                : name;
        return new File(recording.getParentFile(), withoutExtension + ".frames.csv");
    }

    /** The complete sidecar text: the header comments and every row. */
    String toCsv() {
        StringBuilder out = new StringBuilder();
        out.append(COMMENT).append("screenstream frame timeline\n");
        out.append(COMMENT).append("recording_from_ns=").append(baseNs).append('\n');
        out.append(COMMENT).append("timescale=").append(TIMESCALE).append('\n');
        out.append(COLUMNS).append('\n');
        out.append(rows);
        return out.toString();
    }

    /**
     * Writes the sidecar for {@code recording}, atomically, or nothing when no
     * frame was written.
     *
     * @return the sidecar it wrote, or null when there was no frame to describe
     */
    File write(File recording) throws IOException {
        if (frames == 0) {
            return null;
        }
        File target = sidecarFor(recording);
        if (target.getParentFile() != null) {
            target.getParentFile().mkdirs();
        }
        File temporary = new File(target.getPath() + ".tmp");
        FileOutputStream out = new FileOutputStream(temporary);
        try {
            out.write(toCsv().getBytes(StandardCharsets.UTF_8));
            out.flush();
            // The rename is what makes the sidecar whole or absent; syncing the
            // bytes first keeps a power cut from leaving a complete name on an
            // incomplete file.
            out.getFD().sync();
        } finally {
            out.close();
        }
        if (temporary.renameTo(target)) {
            return target;
        }
        // Some filesystems refuse to rename over an existing file. A sidecar
        // from an older run is worth replacing; a failed replace is not silent.
        if (target.delete() && temporary.renameTo(target)) {
            return target;
        }
        temporary.delete();
        throw new IOException("could not move " + temporary + " to " + target);
    }
}
