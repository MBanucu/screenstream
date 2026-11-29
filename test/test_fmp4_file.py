#!/usr/bin/env python3
"""Host checks for the fragmented recording writer; no phone and no codec.

A Java probe drives ``Fmp4FileWriter`` with synthetic samples for the box
layout, and with a real Annex-B H.264 file when ``ffmpeg`` is installed. The
second half is the one that proves the point: ``ffprobe`` reads the written
frames and a decoder plays the file from byte 0, including a file cut cleanly at
a fragment boundary and one cut in the middle of a fragment, which is what a
force-stop or kill leaves behind.
"""

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(HERE))

import screenstream_client as client  # noqa: E402

SOURCES = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream"
PROBE = HERE / "java" / "io" / "github" / "mbanucu" / "screenstream" / "Fmp4FileProbe.java"
BASE_NS = 123_456_789


def sample_count(moof_body):
    """The sample count in a moof body's trun, for the writer's one-track files."""
    for kind, body, size in client.boxes(moof_body):
        if kind != b"traf":
            continue
        for kind2, body2, size2 in client.boxes(moof_body, body, body + size):
            if kind2 != b"trun":
                continue
            return struct.unpack(">I", moof_body[body2 + 4:body2 + 8])[0]
    return None


class Fmp4FileTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the fMP4 file probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-fmp4-file-")
        cls.base = Path(cls.tmp.name)
        cls.classes = cls.base / "classes"
        cls.classes.mkdir()
        sources = [str(SOURCES / "Fmp4.java"),
                   str(SOURCES / "Fmp4FileWriter.java"), str(PROBE)]
        compile_run = subprocess.run(
            [cls.javac, "--release", "17", "-d", str(cls.classes), *sources],
            capture_output=True, text=True)
        if compile_run.returncode != 0:
            raise AssertionError("javac failed:\n" + compile_run.stdout + compile_run.stderr)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def probe(self, *args, timeout=60):
        return subprocess.run(
            [self.java, "-cp", str(self.classes),
             "io.github.mbanucu.screenstream.Fmp4FileProbe", *map(str, args)],
            capture_output=True, text=True, timeout=timeout)

    def ffmpeg_sample(self, out):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("no ffmpeg; the playable-file check needs a real H.264 stream")
        run = subprocess.run(
            [ffmpeg, "-v", "error", "-y", "-f", "lavfi",
             "-i", "testsrc=size=64x64:rate=10", "-t", "1",
             "-pix_fmt", "yuv420p", "-c:v", "libx264", "-bf", "0",
             "-g", "5", "-keyint_min", "5", "-sc_threshold", "0",
             "-x264-params", "aud=1", "-f", "h264", str(out)],
            capture_output=True, text=True, timeout=60)
        if run.returncode != 0:
            self.skipTest("ffmpeg has no usable libx264: " + run.stderr.strip())
        return out

    def ffprobe_frames(self, path):
        ffprobe = shutil.which("ffprobe")
        if not ffprobe:
            self.skipTest("no ffprobe; the playable-file check needs it")
        run = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0", "-count_frames",
             "-show_entries", "stream=nb_read_frames,width,height", "-of", "json",
             str(path)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(0, run.returncode, run.stderr)
        return json.loads(run.stdout)["streams"][0]

    def decodes(self, path):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("no ffmpeg; the playable-file check needs it")
        run = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-f", "null", "-"],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(0, run.returncode, run.stderr)

    def cut_at(self, source, target, offset):
        data = Path(source).read_bytes()
        Path(target).write_bytes(data[:offset])
        return target

    # --- the box layout, without a codec ---------------------------------

    def test_the_init_segment_is_ftyp_moov_then_moof_mdat(self):
        out = self.base / "synthetic.mp4"
        run = self.probe("synthetic", out)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("3 synthetic samples", run.stdout)
        boxes = list(client.read_fmp4(out))
        self.assertEqual([b"ftyp", b"moov", b"moof", b"mdat"],
                         [box.kind for box in boxes])

    def test_the_init_segment_carries_mvex_and_the_device_base(self):
        out = self.base / "synthetic.mp4"
        self.probe("synthetic", out)
        data = out.read_bytes()
        self.assertEqual(BASE_NS, client.base_ns(data))
        moov = next(box for box in client.read_fmp4(data) if box.kind == b"moov")
        self.assertIn(b"mvex", moov.body)
        self.assertIn(b"mvhd", moov.body)
        self.assertIn(b"trak", moov.body)

    def test_the_fragment_counts_its_three_samples(self):
        out = self.base / "synthetic.mp4"
        self.probe("synthetic", out)
        data = out.read_bytes()
        moof = next(box for box in client.read_fmp4(data) if box.kind == b"moof")
        self.assertEqual(3, sample_count(moof.body))

    # --- what a decoder and ffprobe see ----------------------------------

    def real_file(self, name):
        output = self.base / name
        if output.exists():
            return output
        h264 = self.ffmpeg_sample(self.base / "sample.h264")
        run = self.probe("annexb", h264, output, 10, 64, 64)
        self.assertEqual(0, run.returncode, run.stderr)
        self.assertIn("samples from", run.stdout)
        return output

    def test_a_clean_recording_has_every_frame_at_the_capture_size(self):
        path = self.real_file("clean.mp4")
        stream = self.ffprobe_frames(path)
        self.assertEqual(10, int(stream["nb_read_frames"]))
        self.assertEqual(64, int(stream["width"]))
        self.assertEqual(64, int(stream["height"]))
        self.decodes(path)

    def test_the_file_plays_from_byte_zero_without_a_remux(self):
        path = self.real_file("clean.mp4")
        kinds = [box.kind for box in client.read_fmp4(path)]
        self.assertEqual([b"ftyp", b"moov", b"moof", b"mdat", b"moof", b"mdat"], kinds)
        self.decodes(path)

    def test_a_kill_at_a_fragment_boundary_keeps_the_written_frames(self):
        path = self.real_file("clean.mp4")
        boxes = list(client.read_fmp4(path))
        first_mdat = next(box for box in boxes if box.kind == b"mdat")
        stopped = self.cut_at(path, self.base / "stopped-clean.mp4",
                              first_mdat.offset + first_mdat.size)
        self.assertEqual(5, int(self.ffprobe_frames(stopped)["nb_read_frames"]))
        self.decodes(stopped)

    def test_a_kill_inside_a_fragment_still_reads_the_earlier_ones(self):
        path = self.real_file("clean.mp4")
        boxes = list(client.read_fmp4(path))
        last_mdat = [box for box in boxes if box.kind == b"mdat"][-1]
        stopped = self.cut_at(path, self.base / "stopped-mid.mp4",
                              last_mdat.offset + last_mdat.size // 2)
        self.assertEqual(5, int(self.ffprobe_frames(stopped)["nb_read_frames"]))
        self.decodes(stopped)


if __name__ == "__main__":
    unittest.main()
