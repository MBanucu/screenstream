package io.github.mbanucu.screenstream;

import java.io.BufferedOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * The recording file as a fragmented MP4, rather than a flat one finalised at
 * the end.
 *
 * <p>{@code MediaMuxer} writes the index ({@code moov}) only in {@code stop()}.
 * A run that is killed, force-stopped, or whose process dies leaves samples and
 * no index, which no player can open - exactly the run a test harness records.
 * This uses the same boxes as the live stream: an init segment whose {@code moov}
 * carries {@code mvex}, then one {@code moof} in front of each fragment's
 * {@code mdat}. A reader starts at any fragment boundary and plays what follows,
 * so a file that stops mid-run is still a video from its first frame.
 *
 * <p>Fragments close on a keyframe when there is one, or sooner at about a
 * second, a megabyte or sixty samples, so a kill loses at most the samples since
 * the last flush rather than the whole run. Each fragment is flushed to the
 * operating system as it is written; a process kill does not take those bytes
 * with it.
 *
 * <p>This is deliberately plain {@code java.io} and the same {@link Fmp4} boxes
 * the socket uses, with the encoder's csd buffers instead of a
 * {@code MediaFormat}: that keeps the layout testable on a host with no codec.
 */
final class Fmp4FileWriter {

    /** Close a fragment at a keyframe, or at these bounds when none arrives. */
    private static final int MAX_SAMPLES = 60;
    private static final int MAX_BYTES = 1 << 20;
    private static final long MAX_SPAN_US = 1_000_000;

    private final File file;
    private final OutputStream out;
    private final List<Fmp4.Sample> pending = new ArrayList<>();
    private long pendingBytes;
    private long sequence;
    /** The tick the last written fragment ends on, or -1 before the first. */
    private long endTicks = -1;
    private long frames;
    private long bytes;
    private boolean started;
    private boolean finished;

    Fmp4FileWriter(File file) throws IOException {
        this.file = file;
        this.out = new BufferedOutputStream(new FileOutputStream(file));
    }

    File file() {
        return file;
    }

    /** Samples written to the file so far. */
    long frames() {
        return frames;
    }

    /** Bytes written, boxes included. */
    long bytes() {
        return bytes;
    }

    /**
     * Writes the init segment. Called once, before the first sample, when the
     * encoder has announced its format.
     *
     * @param baseNs the device clock's reading for the track's zero, or zero when
     *     there is none yet; the same value the live stream puts in its init
     */
    void start(byte[] csd0, byte[] csd1, int width, int height, long baseNs)
            throws IOException {
        if (started || finished) {
            return;
        }
        byte[] init = Fmp4.init(wrap(csd0), wrap(csd1), width, height, baseNs);
        out.write(init);
        bytes += init.length;
        started = true;
    }

    /**
     * Adds one encoded access unit, in whatever form the encoder produced it
     * (Annex-B or length-prefixed), and flushes when a fragment is complete.
     */
    void write(byte[] data, long ptsUs, boolean key) throws IOException {
        if (!started || finished) {
            return;
        }
        if (key && !pending.isEmpty()) {
            flush();
        }
        byte[] prefixed = Fmp4.lengthPrefixed(data);
        pending.add(new Fmp4.Sample(prefixed, ptsUs, key));
        pendingBytes += prefixed.length;
        long span = ptsUs - pending.get(0).ptsUs;
        if (pending.size() >= MAX_SAMPLES || pendingBytes >= MAX_BYTES
                || span >= MAX_SPAN_US) {
            flush();
        }
    }

    /** Flushes the last fragment and closes the file; safe to call twice. */
    void finish() throws IOException {
        if (finished) {
            return;
        }
        if (started) {
            flush();
        }
        finished = true;
        out.flush();
        out.close();
    }

    /** Writes one fragment: its {@code moof}, then an {@code mdat} of samples. */
    private void flush() throws IOException {
        if (pending.isEmpty()) {
            return;
        }
        long base = pending.get(0).ptsUs * Fmp4.TIMESCALE / 1_000_000L;
        if (endTicks >= 0 && base <= endTicks) {
            // The track's time must not go backwards when the encoder restarted
            // its clock or two samples land inside the same tick.
            base = endTicks + 1;
        }
        Fmp4.Frag frag = Fmp4.fragment(sequence++, base, pending);
        out.write(frag.moof);
        int size = 8;
        for (Fmp4.Sample sample : pending) {
            size += sample.data.length;
        }
        writeInt(size);
        out.write('m');
        out.write('d');
        out.write('a');
        out.write('t');
        for (Fmp4.Sample sample : pending) {
            out.write(sample.data);
        }
        // The bytes have to reach the kernel: a kill after this point still leaves
        // a complete fragment, which is the whole reason for writing this way.
        out.flush();
        frames += pending.size();
        bytes += frag.moof.length + size;
        endTicks = base + frag.ticks;
        pending.clear();
        pendingBytes = 0;
    }

    private void writeInt(int value) throws IOException {
        out.write(value >>> 24);
        out.write(value >>> 16);
        out.write(value >>> 8);
        out.write(value);
    }

    private static java.nio.ByteBuffer wrap(byte[] data) {
        return data == null ? null : java.nio.ByteBuffer.wrap(data);
    }
}
