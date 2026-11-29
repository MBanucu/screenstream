package io.github.mbanucu.screenstream;

import android.media.Image;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.os.Bundle;
import android.util.Log;

import java.io.File;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.List;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.TimeUnit;

/**
 * The display as an H.264 track in a fragmented MP4 file.
 *
 * <p>The file is written by {@link Fmp4FileWriter}: an init segment and then a
 * fragment per group of samples, flushed as the run goes. That is what makes a
 * force-stopped recording playable instead of leaving samples without an index;
 * a clean {@link #stop()} only has to finish the last fragment.
 *
 * <p>Recording has to share the one virtual display a projection allows - a second
 * {@code createVirtualDisplay} on the same token is refused and invalidates the
 * capture - so this is fed the frames the raw stream already copied, and encodes
 * them itself. That has one property worth having: the video and the socket carry
 * the same frames, so a picture in the file and a frame number in a test answer are
 * the same capture, not two that were taken close together.
 *
 * <p>They are not the same *index*, though. The recording starts at whatever frame
 * the stream had reached, so the file's first frame is stream frame n and not 0;
 * and this drops a frame when the encoder is busy, so the file's frames are a
 * subset. What is exact is the time: a frame's timestamp is the stream's own,
 * shifted so the file starts at zero, and {@link #startedAtUs()} is that shift.
 * A test therefore locates its picture at {@code ts_ns - recording_from_ns}, which
 * is what the status file reports.
 *
 * <p>The cost is the colour conversion the compositor would otherwise do: the
 * encoder wants YUV and the stream is RGBA, so this converts on its own thread and
 * drops frames the encoder cannot keep up with. A still screen is seeded with its
 * last composited frame when the recording starts, so it becomes a one-frame MP4
 * rather than an empty file; a busy screen records at whatever rate the conversion
 * allows.
 *
 * <p>Timestamps are the stream's own presentation times, shifted so the file starts
 * at zero.
 */
final class Recorder {

    private static final String TAG = "ScreenStream";
    private static final String MIME = MediaFormat.MIMETYPE_VIDEO_AVC;
    private static final int FRAME_RATE = 30;
    /** A keyframe every two seconds: what players and RTMP ingest both expect. */
    private static final int I_FRAME_SECONDS = 2;
    /** Two frames of slack between capture and conversion; older ones are dropped. */
    private static final int QUEUE = 2;
    private static final long DRAIN_MS = 5000;

    private final MediaCodec codec;
    /** Null when this encoder exists only to feed the live stream, not a file. */
    private final Fmp4FileWriter writer;
    private final File file;
    private final int width, height;
    private final Thread worker;
    private final ArrayBlockingQueue<ScreenStream.Frame> queue = new ArrayBlockingQueue<>(QUEUE);
    /** Consumers of the encoded samples besides the file; see {@link Sink}. */
    private final List<Sink> sinks = new CopyOnWriteArrayList<>();
    private final RecordingClock clock = new RecordingClock();
    /** The frame mapping written beside the file at finalisation. */
    private final FrameTimeline timeline = new FrameTimeline();
    private volatile MediaFormat outputFormat;
    /** The encoder's codec-specific buffers, copied for the file's init segment. */
    private byte[] csd0, csd1;

    private volatile boolean ending;
    private volatile boolean closed;
    private volatile String failure;

    /**
     * Something else that wants the encoded samples: the live stream is one.
     *
     * <p>It sees exactly what the file gets - same frames, same timestamps - so a
     * viewer and the recording cannot disagree about what the screen showed. The
     * buffer passed to {@link #sample} is the encoder's and is only borrowed: a sink
     * that keeps anything copies it.
     */
    interface Sink {
        /** Called once, before the first sample, with the encoder's actual format. */
        void format(MediaFormat format);

        void sample(ByteBuffer buffer, MediaCodec.BufferInfo info);
    }

    /**
     * Starts encoding; {@code file} may be null, which makes it a live encoder with
     * no archive. The caller owns {@link #stop()}.
     */
    static Recorder start(File file, int width, int height) throws IOException {
        MediaFormat format = MediaFormat.createVideoFormat(MIME, width, height);
        format.setInteger(MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible);
        // About 0.12 bits per pixel per frame at 30 fps: 13.8 Mbps at 1440x3200,
        // 3.4 at half size. Clamped so a small display is not starved and a big one
        // does not make a file nothing will play.
        int bitrate = Math.max(2_000_000, Math.min(20_000_000, width * height * 3));
        format.setInteger(MediaFormat.KEY_BIT_RATE, bitrate);
        format.setInteger(MediaFormat.KEY_FRAME_RATE, FRAME_RATE);
        format.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, I_FRAME_SECONDS);
        MediaCodec codec = MediaCodec.createEncoderByType(MIME);
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        Fmp4FileWriter writer = file == null ? null : new Fmp4FileWriter(file);
        Recorder recorder = new Recorder(codec, writer, file, width, height);
        codec.start();
        recorder.worker.start();
        return recorder;
    }

    private Recorder(MediaCodec codec, Fmp4FileWriter writer, File file, int width, int height) {
        this.codec = codec;
        this.writer = writer;
        this.file = file;
        this.width = width;
        this.height = height;
        this.worker = new Thread(this::run, "screen-stream-record");
    }

    File file() {
        return file;
    }

    /** The encoder component in use, e.g. c2.mtk.avc.encoder for the hardware one. */
    String codecName() {
        return codec.getName();
    }

    /** The encoder's format, or null until it has produced one. */
    MediaFormat format() {
        return outputFormat;
    }

    void addSink(Sink sink) {
        if (sink != null && !sinks.contains(sink)) {
            sinks.add(sink);
            MediaFormat known = outputFormat;
            if (known != null) {
                sink.format(known);
            }
        }
    }

    void removeSink(Sink sink) {
        sinks.remove(sink);
    }

    /**
     * Asks the encoder for a keyframe now.
     *
     * <p>A viewer that attaches mid-stream cannot decode anything until one arrives,
     * and waiting for the periodic one would show a blank screen for up to two
     * seconds. Safe to call from any thread; a codec that has stopped ignores it.
     */
    void requestSync() {
        try {
            Bundle parameters = new Bundle();
            parameters.putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0);
            codec.setParameters(parameters);
        } catch (RuntimeException ignored) {
            // Stopped or broken: the next viewer will attach to a new encoder.
        }
    }

    /**
     * Presentation time of the file's first frame, in the device's clock, or -1
     * while there is none. This is what the file's zero is on the stream's clock.
     */
    long startedAtUs() {
        return clock.baseUs();
    }

    long frames() {
        return clock.frames();
    }

    /** How long the file is so far, from the last timestamp written. */
    long milliseconds() {
        return clock.milliseconds();
    }

    /** Why it stopped early, or null. */
    String failure() {
        return failure;
    }

    /**
     * Hands one changed frame to the encoder.
     *
     * <p>Called on the capture thread, so it only queues: the conversion and the
     * encoding are someone else's work. The caller has counted a holder, so a frame
     * that does not fit is released here and never blocks the screen.
     */
    /** True once the encoder has stopped, whether it was asked to or it failed. */
    boolean closed() {
        return closed;
    }

    boolean offer(ScreenStream.Frame frame) {
        if (closed || ending) {
            return false;
        }
        ScreenStream.Frame stale = queue.poll();
        if (stale != null) {
            stale.release();
        }
        return queue.offer(frame);
    }

    /** Ends the track and finalises the file, waiting for the index to be written. */
    void stop() {
        ending = true;
        if (Thread.currentThread() != worker) {
            try {
                worker.join(DRAIN_MS);
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
            }
        }
        close();
    }

    private void run() {
        try {
            while (true) {
                ScreenStream.Frame frame = queue.poll(200, TimeUnit.MILLISECONDS);
                if (frame != null) {
                    try {
                        encode(frame);
                    } finally {
                        frame.release();
                    }
                    drain(0);
                } else if (ending) {
                    break;
                } else {
                    drain(0);
                }
            }
            endOfStream();
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
        } catch (RuntimeException broke) {
            failure = String.valueOf(broke);
            Log.w(TAG, "recording broke", broke);
        } finally {
            close();
        }
    }

    /** Converts one RGBA frame into the encoder's input and queues it. */
    private void encode(ScreenStream.Frame frame) {
        int index = codec.dequeueInputBuffer(10_000);
        if (index < 0) {
            // The encoder has no room: this frame is dropped rather than waited for.
            return;
        }
        ByteBuffer input = codec.getInputBuffer(index);
        Image in = codec.getInputImage(index);
        if (input == null || in == null) {
            codec.queueInputBuffer(index, 0, 0, 0, 0);
            return;
        }
        convert(frame, in);
        // The size is the input buffer's, not the sum of what the planes report:
        // the planes are views with their own padding and add up to more than the
        // buffer the encoder will accept.
        int size = input.capacity();
        codec.queueInputBuffer(index, 0, size, clock.baseFor(frame.timestampNs), 0);
    }

    /**
     * RGBA to YUV 4:2:0 in whatever layout the encoder asked for, one plane at a
     * time and by stride, because "flexible" means the layout is the device's.
     */
    private void convert(ScreenStream.Frame frame, Image in) {
        Image.Plane[] planes = in.getPlanes();
        Image.Plane yp = planes[0], up = planes[1], vp = planes[2];
        ByteBuffer yb = yp.getBuffer(), ub = up.getBuffer(), vb = vp.getBuffer();
        int yRow = yp.getRowStride(), yStep = yp.getPixelStride();
        int uRow = up.getRowStride(), uStep = up.getPixelStride();
        int vRow = vp.getRowStride(), vStep = vp.getPixelStride();
        byte[] rgba = frame.pixels;
        int stride = frame.stride;
        for (int row = 0; row < height; row++) {
            int source = row * stride;
            int yAt = row * yRow;
            boolean chromaRow = (row & 1) == 0;
            int chromaAt = (row >> 1) * uRow;
            int vAt = (row >> 1) * vRow;
            for (int col = 0; col < width; col++) {
                int at = source + col * 4;
                int r = rgba[at] & 0xff;
                int g = rgba[at + 1] & 0xff;
                int b = rgba[at + 2] & 0xff;
                int y = ((66 * r + 129 * g + 25 * b + 128) >> 8) + 16;
                yb.put(yAt + col * yStep, clamp(y));
                if (chromaRow && (col & 1) == 0) {
                    // One chroma sample per 2x2 block, taken from its first pixel:
                    // screen content is mostly luma, and averaging would cost twice
                    // the multiplies for a difference nothing here can see.
                    ub.put(chromaAt + (col >> 1) * uStep,
                            clamp(((-38 * r - 74 * g + 112 * b + 128) >> 8) + 128));
                    vb.put(vAt + (col >> 1) * vStep,
                            clamp(((112 * r - 94 * g - 18 * b + 128) >> 8) + 128));
                }
            }
        }
    }

    private static byte clamp(int value) {
        return (byte) (value < 0 ? 0 : Math.min(value, 255));
    }

    /** Writes whatever the encoder has ready. */
    private void drain(int timeoutUs) {
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        while (true) {
            int index = codec.dequeueOutputBuffer(info, timeoutUs);
            if (index == MediaCodec.INFO_TRY_AGAIN_LATER) {
                return;
            }
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                announce(codec.getOutputFormat());
                continue;
            }
            if (index < 0) {
                continue;
            }
            write(index, info);
            boolean end = (info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0;
            codec.releaseOutputBuffer(index, false);
            if (end) {
                return;
            }
            timeoutUs = 0;
        }
    }

    /** Puts the encoder's format where the file and every sink can see it. */
    private void announce(MediaFormat format) {
        outputFormat = format;
        if (writer != null) {
            csd0 = copy(format.getByteBuffer("csd-0"));
            csd1 = copy(format.getByteBuffer("csd-1"));
        }
        for (Sink sink : sinks) {
            sink.format(format);
        }
    }

    /** A codec buffer as a byte array, or null; the format may be reused. */
    private static byte[] copy(ByteBuffer buffer) {
        if (buffer == null) {
            return null;
        }
        ByteBuffer source = buffer.duplicate();
        source.rewind();
        byte[] out = new byte[source.remaining()];
        source.get(out);
        return out;
    }

    private void write(int index, MediaCodec.BufferInfo info) {
        ByteBuffer buffer = codec.getOutputBuffer(index);
        if (buffer == null || info.size <= 0
                || (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0) {
            return;
        }
        if (writer != null) {
            byte[] data = new byte[info.size];
            ByteBuffer source = buffer.duplicate();
            source.position(info.offset);
            source.limit(info.offset + info.size);
            source.get(data);
            boolean key = (info.flags & MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0;
            try {
                // The base is fixed by the frame queued for this sample, so it is
                // already known when the first output arrives; a recording with no
                // frame never writes an init segment.
                writer.start(csd0, csd1, width, height,
                        Math.max(0, clock.baseUs()) * 1000);
                writer.write(data, info.presentationTimeUs, key);
            } catch (IOException failed) {
                throw new IllegalStateException("could not write the recording", failed);
            }
        }
        // The socket is unchanged: it gets the encoder's own Annex-B buffer, not
        // the copy the file had to make for its length-prefixed samples.
        for (Sink sink : sinks) {
            sink.sample(buffer, info);
        }
        // The base is fixed by the frame queued for this sample, so the row's
        // device time is the same shift the MP4's PTS went through.
        if (writer != null) {
            timeline.record(info.presentationTimeUs, clock.baseUs() * 1000);
        }
        clock.wrote(info.presentationTimeUs);
    }

    /** Asks the encoder for its last frames and waits for the end-of-stream flag. */
    private void endOfStream() {
        try {
            int index = codec.dequeueInputBuffer(100_000);
            if (index >= 0) {
                codec.queueInputBuffer(index, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM);
            }
        } catch (RuntimeException ignored) {
            // An encoder that already failed does not need telling.
        }
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();
        long deadline = System.currentTimeMillis() + DRAIN_MS;
        while (System.currentTimeMillis() < deadline) {
            int index = codec.dequeueOutputBuffer(info, 10_000);
            if (index == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                announce(codec.getOutputFormat());
                continue;
            }
            if (index < 0) {
                continue;
            }
            write(index, info);
            boolean end = (info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0;
            codec.releaseOutputBuffer(index, false);
            if (end) {
                return;
            }
        }
    }

    private synchronized void close() {
        // The worker closes when it ends, and stop() closes after waiting for it:
        // whichever gets here first releases, the other returns.
        if (closed) {
            return;
        }
        closed = true;
        ScreenStream.Frame pending = queue.poll();
        if (pending != null) {
            pending.release();
        }
        try {
            codec.stop();
        } catch (RuntimeException ignored) {
            // A codec that already failed does not need stopping.
        }
        codec.release();
        if (writer == null) {
            return;
        }
        // Fragments were flushed as they were written, so what is left is the last
        // fragment: finishing it makes a clean file, and a kill before this point
        // still leaves every earlier fragment playable.
        boolean complete = true;
        try {
            writer.finish();
        } catch (IOException | RuntimeException failed) {
            complete = false;
            failure = String.valueOf(failed);
            Log.w(TAG, "could not finish the recording", failed);
        }
        // The sidecar is what turns the container's PTS into the device clock, so
        // it is finished before close() returns and a `recording` reply is sent.
        // A missing sidecar does not make the MP4 unplayable, so it is logged
        // rather than reported as the recording's failure. When the last fragment
        // could not be finished, a timeline that includes it would claim frames
        // the file may not have, so none is written.
        if (!complete) {
            return;
        }
        try {
            timeline.write(file);
        } catch (IOException | RuntimeException failed) {
            Log.w(TAG, "could not write the frame timeline", failed);
        }
    }
}
