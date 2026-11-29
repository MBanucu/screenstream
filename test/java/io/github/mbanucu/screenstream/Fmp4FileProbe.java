package io.github.mbanucu.screenstream;

import java.io.ByteArrayOutputStream;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.util.ArrayList;
import java.util.List;

/**
 * The Java half of {@code test/test_fmp4_file.py}.
 *
 * <p>It drives {@link Fmp4FileWriter} without Android: either with synthetic
 * samples, for a pure box-layout check, or with an Annex-B H.264 file that
 * {@code ffmpeg} produced, so the test can ask {@code ffprobe} and a decoder
 * whether the written file is a real video. It uses the same {@link Fmp4} boxes
 * and the same writer the recorder uses.
 *
 * <p>Usage: {@code Fmp4FileProbe synthetic <out.mp4>} or
 * {@code Fmp4FileProbe annexb <in.h264> <out.mp4> <fps> <width> <height>}.
 */
public final class Fmp4FileProbe {

    private static final long BASE_NS = 123_456_789L;

    private Fmp4FileProbe() {
    }

    public static void main(String[] args) throws Exception {
        if (args.length == 2 && "synthetic".equals(args[0])) {
            synthetic(Paths.get(args[1]));
            return;
        }
        if (args.length == 6 && "annexb".equals(args[0])) {
            annexb(Paths.get(args[1]), Paths.get(args[2]),
                    Integer.parseInt(args[3]), Integer.parseInt(args[4]),
                    Integer.parseInt(args[5]));
            return;
        }
        throw new IllegalArgumentException(
                "usage: synthetic <out.mp4> | annexb <in.h264> <out.mp4> <fps> <w> <h>");
    }

    /** Three samples with a ready-made csd-0, enough to inspect the boxes. */
    private static void synthetic(Path out) throws Exception {
        byte[] avcC = {
            1, 0x42, 0x00, 0x1f, (byte) 0xff, (byte) 0xe1,
            0x00, 0x04, 0x67, 0x42, 0x00, 0x1f,
        };
        Fmp4FileWriter writer = new Fmp4FileWriter(out.toFile());
        writer.start(avcC, null, 64, 64, BASE_NS);
        writer.write(nal(5, 1), 0, true);
        writer.write(nal(1, 2), 100_000, false);
        writer.write(nal(1, 3), 200_000, false);
        writer.finish();
        System.out.println("fmp4 file: " + writer.frames() + " synthetic samples, "
                + writer.bytes() + " bytes");
    }

    /** Real Annex-B access units, split at AUDs, with the stream's own SPS/PPS. */
    private static void annexb(Path input, Path out, int fps, int width, int height)
            throws Exception {
        byte[] data = Files.readAllBytes(input);
        List<Nal> nals = nals(data);
        byte[] sps = null;
        byte[] pps = null;
        for (Nal nal : nals) {
            if (nal.type == 7 && sps == null) {
                sps = data(nal, data);
            } else if (nal.type == 8 && pps == null) {
                pps = data(nal, data);
            }
        }
        if (sps == null) {
            throw new IllegalStateException("the input has no SPS");
        }

        List<byte[]> units = new ArrayList<>();
        List<Boolean> keys = new ArrayList<>();
        ByteArrayOutputStream group = new ByteArrayOutputStream();
        boolean groupHasPicture = false;
        boolean groupHasKey = false;
        for (Nal nal : nals) {
            if (nal.type == 7 || nal.type == 8) {
                // The configuration record carries these; a sample does not.
                continue;
            }
            if (nal.type == 9 && group.size() > 0) {
                add(group, groupHasKey, units, keys);
                group = new ByteArrayOutputStream();
                groupHasPicture = false;
                groupHasKey = false;
            }
            if (nal.type >= 1 && nal.type <= 5) {
                if (groupHasPicture) {
                    add(group, groupHasKey, units, keys);
                    group = new ByteArrayOutputStream();
                    groupHasKey = false;
                }
                groupHasPicture = true;
                if (nal.type == 5) {
                    groupHasKey = true;
                }
            }
            group.write(data, nal.start, nal.end - nal.start);
            if (nal.type == 9) {
                // The AUD opens the next group but is not itself a picture.
                groupHasPicture = false;
            }
        }
        add(group, groupHasKey, units, keys);
        if (units.isEmpty()) {
            throw new IllegalStateException("the input has no access units");
        }

        Fmp4FileWriter writer = new Fmp4FileWriter(out.toFile());
        writer.start(sps, pps, width, height, BASE_NS);
        long intervalUs = 1_000_000L / Math.max(1, fps);
        for (int i = 0; i < units.size(); i++) {
            writer.write(units.get(i), i * intervalUs, keys.get(i));
        }
        writer.finish();
        System.out.println("fmp4 file: " + writer.frames() + " samples from " + input);
    }

    private static void add(ByteArrayOutputStream group, boolean key,
                            List<byte[]> units, List<Boolean> keys) {
        if (group.size() == 0) {
            return;
        }
        units.add(group.toByteArray());
        keys.add(key);
    }

    private static byte[] nal(int type, int fill) {
        return new byte[]{0, 0, 0, 1, (byte) (0x60 | type), (byte) fill};
    }

    private static byte[] data(Nal nal, byte[] source) {
        byte[] out = new byte[nal.end - nal.start];
        System.arraycopy(source, nal.start, out, 0, out.length);
        return out;
    }

    /** One NAL unit, start code included, from its start to the next one. */
    private static final class Nal {
        final int start;
        final int end;
        final int type;

        Nal(int start, int end, int type) {
            this.start = start;
            this.end = end;
            this.type = type;
        }
    }

    private static List<Nal> nals(byte[] data) {
        List<int[]> starts = new ArrayList<>();
        int at = 0;
        while (at + 3 <= data.length) {
            boolean four = at + 4 <= data.length && data[at] == 0
                    && data[at + 1] == 0 && data[at + 2] == 0 && data[at + 3] == 1;
            boolean three = data[at] == 0 && data[at + 1] == 0 && data[at + 2] == 1;
            if (!four && !three) {
                at++;
                continue;
            }
            int length = four ? 4 : 3;
            starts.add(new int[]{at, at + length});
            at += length;
        }
        List<Nal> found = new ArrayList<>();
        for (int i = 0; i < starts.size(); i++) {
            int start = starts.get(i)[0];
            int payload = starts.get(i)[1];
            int end = i + 1 < starts.size() ? starts.get(i + 1)[0] : data.length;
            int type = payload < data.length ? data[payload] & 0x1f : 0;
            found.add(new Nal(start, end, type));
        }
        return found;
    }
}
