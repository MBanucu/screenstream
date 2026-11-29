package io.github.mbanucu.screenstream;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.List;

/**
 * The Java half of {@code test/test_recording.py}.
 *
 * <p>It drives the Android-free recording bookkeeping - the file's zero, the
 * presentation times and the frame counts - and formats the recording block of
 * a status reply before, during and after a recording. It writes one file per
 * case, so the Python test reads the same key=value lines a caller would.
 *
 * <p>Usage: {@code java ... io.github.mbanucu.screenstream.RecordingProbe <output>}.
 */
public final class RecordingProbe {

    private static final List<String> SUMMARY = new ArrayList<>();
    private static final long BASE_NS = 96_062_113_747_000L;
    private static final long FIRST_NS = BASE_NS + 123;
    private static final long SECOND_NS = FIRST_NS + 3_000_000_000L;

    private RecordingProbe() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length != 1) {
            throw new IllegalArgumentException("usage: RecordingProbe <output-directory>");
        }
        Path out = Paths.get(args[0]);
        Files.createDirectories(out);

        RecordingClock clock = new RecordingClock();
        note("before_base", clock.baseUs());
        note("before_frames", clock.frames());
        note("before_ms", clock.milliseconds());
        write(out, "report-unknown.txt", report(null, 0, 0, -1, true, true));

        long firstPts = clock.baseFor(FIRST_NS);
        clock.wrote(firstPts);
        note("first_pts", firstPts);
        note("first_base", clock.baseUs());
        note("first_frames", clock.frames());
        note("first_ms", clock.milliseconds());
        write(out, "report-first.txt", report("/tmp/screen-first.mp4",
                clock.frames(), clock.milliseconds(), clock.baseUs(), true, true));

        long secondPts = clock.baseFor(SECOND_NS);
        clock.wrote(secondPts);
        note("second_pts", secondPts);
        note("second_base", clock.baseUs());
        note("second_frames", clock.frames());
        note("second_ms", clock.milliseconds());
        write(out, "report-final.txt", report(null, clock.frames(),
                clock.milliseconds(), clock.baseUs(), false, true));

        long backwardsPts = clock.baseFor(FIRST_NS - 5_000_000_000L);
        note("backwards_pts", backwardsPts);
        note("backwards_base", clock.baseUs());
        note("backwards_frames", clock.frames());

        write(out, "report-none.txt", report(null, 0, 0, 0, false, false));
        write(out, "report-zero-final.txt", report(null, 0, 0, -1, false, true));
        write(out, "report-zero-base.txt", report(null, 1, 0, 0, true, true));

        // The sidecar: an empty timeline writes nothing, a populated one names the
        // file beside the MP4 and every row carries the same base the reply does.
        FrameTimeline timeline = new FrameTimeline();
        File recording = out.resolve("screen-20260101-120000.mp4").toFile();
        note("timeline_empty_written", timeline.write(recording) == null ? 0 : 1);
        note("timeline_empty_frames", timeline.frames());
        timeline.record(0, BASE_NS);
        timeline.record(99_000, BASE_NS);
        timeline.record(3_000_000, BASE_NS);
        File sidecar = timeline.write(recording);
        note("timeline_frames", timeline.frames());
        note("timeline_base", timeline.baseNs());
        note("timeline_written", sidecar == null ? 0 : 1);
        note("timeline_name", "screen-20260101-120000.frames.csv".equals(
                sidecar == null ? "" : sidecar.getName()) ? 1 : 0);

        // A second finalisation over the same path replaces the sidecar whole.
        FrameTimeline replacement = new FrameTimeline();
        File replaced = out.resolve("screen-20260101-130000.mp4").toFile();
        replacement.record(0, BASE_NS);
        replacement.write(replaced);
        replacement.record(1_000_000, BASE_NS);
        File second = replacement.write(replaced);
        note("timeline_replaced", second != null && second.equals(
                FrameTimeline.sidecarFor(replaced)) ? 1 : 0);

        Files.write(out.resolve("summary.txt"),
                (String.join("\n", SUMMARY) + "\n").getBytes(StandardCharsets.UTF_8));
        System.out.println("recording: startedAtUs, PTS shift and frame counts checked");
        System.out.println("recording: known/unknown/none reply states checked");
        System.out.println("recording: sidecar format, naming and atomic replace checked");
    }

    private static String report(String file, long frames, long ms, long baseUs,
                                 boolean recording, boolean anyRecording) {
        StringBuilder out = new StringBuilder();
        RecordingReport.append(out, file, frames, ms, baseUs, recording, anyRecording);
        return out.toString();
    }

    private static void write(Path out, String name, String body) throws Exception {
        Files.write(out.resolve(name), body.getBytes(StandardCharsets.UTF_8));
    }

    private static void note(String key, long value) {
        SUMMARY.add(key + "=" + value);
    }
}
