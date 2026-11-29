#!/usr/bin/env python3
"""Host-side checks for the recording clock and its reply fields.

No phone, no codec and no Android: ``RecordingClock`` and ``RecordingReport``
are plain ``java.*``, so a small Java probe fixes a file's zero with fake device
timestamps and formats the recording block of a status reply. This test reads
the probe's summary and replies as a caller would, including the case that used
to be a misleading ``recording_from_ns=0``.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "client"))

import screenstream_client as client  # noqa: E402

SOURCES = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream"
PURE = ("RecordingClock.java", "RecordingReport.java", "FrameTimeline.java")
PROBE = (ROOT / "test" / "java" / "io" / "github" / "mbanucu" / "screenstream"
         / "RecordingProbe.java")
APP_DOC = ROOT / "docs" / "app.md"

BASE_NS = 96_062_113_747_000


def fields(text):
    return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)


class RecordingTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the recording probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-recording-")
        base = Path(cls.tmp.name)
        cls.classes = base / "classes"
        cls.output = base / "out"
        cls.classes.mkdir()
        cls.output.mkdir()
        sources = [str(SOURCES / name) for name in PURE]
        sources.append(str(PROBE))
        compile_run = subprocess.run(
            [cls.javac, "--release", "17", "-d", str(cls.classes), *sources],
            capture_output=True, text=True)
        if compile_run.returncode != 0:
            raise AssertionError("javac failed:\n" + compile_run.stdout + compile_run.stderr)
        cls.probe = subprocess.run(
            [cls.java, "-cp", str(cls.classes),
             "io.github.mbanucu.screenstream.RecordingProbe", str(cls.output)],
            capture_output=True, text=True, timeout=30)
        if cls.probe.returncode != 0:
            raise AssertionError("probe failed:\n" + cls.probe.stdout + cls.probe.stderr)
        cls.summary = {}
        for line in (cls.output / "summary.txt").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.summary[key] = int(value)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def reply(self, name):
        return fields((self.output / name).read_text(encoding="utf-8"))

    def test_probe_says_what_it_checked(self):
        self.assertIn("startedAtUs, PTS shift and frame counts", self.probe.stdout)
        self.assertIn("known/unknown/none reply states", self.probe.stdout)
        self.assertIn("sidecar format, naming and atomic replace", self.probe.stdout)

    def test_before_a_frame_the_base_is_unknown_and_nothing_is_counted(self):
        self.assertEqual(-1, self.summary["before_base"])
        self.assertEqual(0, self.summary["before_frames"])
        self.assertEqual(0, self.summary["before_ms"])

    def test_the_first_frame_is_file_zero_and_fixes_the_device_base(self):
        self.assertEqual(0, self.summary["first_pts"])
        self.assertEqual(BASE_NS // 1000, self.summary["first_base"])
        self.assertEqual(1, self.summary["first_frames"])
        self.assertEqual(0, self.summary["first_ms"])

    def test_later_frames_keep_the_base_and_carry_their_offset(self):
        self.assertEqual(3_000_000, self.summary["second_pts"])
        self.assertEqual(BASE_NS // 1000, self.summary["second_base"])
        self.assertEqual(2, self.summary["second_frames"])
        self.assertEqual(3000, self.summary["second_ms"])

    def test_a_timestamp_that_goes_backwards_is_clamped_not_negative(self):
        self.assertEqual(0, self.summary["backwards_pts"])
        self.assertEqual(BASE_NS // 1000, self.summary["backwards_base"])
        self.assertEqual(2, self.summary["backwards_frames"])

    def test_a_running_recording_without_a_frame_says_unknown_not_zero(self):
        reply = self.reply("report-unknown.txt")
        self.assertEqual("-", reply["recording"])
        self.assertEqual("0", reply["recorded_frames"])
        self.assertEqual("-", reply["recording_from_ns"])
        self.assertEqual("unknown", reply["recording_from_ns_state"])

    def test_the_first_written_frame_reports_a_positive_base(self):
        reply = self.reply("report-first.txt")
        self.assertEqual("/tmp/screen-first.mp4", reply["recording"])
        self.assertEqual("1", reply["recorded_frames"])
        self.assertEqual(str(BASE_NS), reply["recording_from_ns"])
        self.assertEqual("known", reply["recording_from_ns_state"])

    def test_a_final_recording_keeps_the_numeric_base_the_harness_reads(self):
        reply = self.reply("report-final.txt")
        self.assertEqual("-", reply["recording"])
        self.assertEqual("2", reply["recorded_frames"])
        self.assertEqual("3000", reply["recorded_ms"])
        self.assertEqual(str(BASE_NS), reply["recording_from_ns"])
        self.assertEqual("known", reply["recording_from_ns_state"])

    def test_no_recording_keeps_the_historical_zero_but_names_the_state(self):
        reply = self.reply("report-none.txt")
        self.assertEqual("0", reply["recording_from_ns"])
        self.assertEqual("none", reply["recording_from_ns_state"])

    def test_a_finished_recording_with_no_frames_claims_no_timeline(self):
        reply = self.reply("report-zero-final.txt")
        self.assertEqual("-", reply["recording_from_ns"])
        self.assertEqual("unknown", reply["recording_from_ns_state"])

    def test_a_zero_base_with_frames_is_still_never_reported_as_zero(self):
        reply = self.reply("report-zero-base.txt")
        self.assertEqual("-", reply["recording_from_ns"])
        self.assertEqual("unknown", reply["recording_from_ns_state"])
        self.assertNotEqual("0", reply["recording_from_ns"])

    def test_an_empty_timeline_writes_no_sidecar(self):
        self.assertEqual(0, self.summary["timeline_empty_written"])
        self.assertEqual(0, self.summary["timeline_empty_frames"])

    def test_the_sidecar_is_named_beside_its_recording(self):
        self.assertEqual(1, self.summary["timeline_written"])
        self.assertEqual(1, self.summary["timeline_name"])
        self.assertTrue((self.output / "screen-20260101-120000.frames.csv").exists())
        self.assertFalse((self.output / "screen-20260101-120000.frames.csv.tmp").exists())

    def test_the_sidecar_header_names_the_base_and_timescale(self):
        text = (self.output / "screen-20260101-120000.frames.csv").read_text(
            encoding="utf-8")
        self.assertIn("# recording_from_ns=%d\n" % BASE_NS, text)
        self.assertIn("# timescale=90000\n", text)
        self.assertIn("number,pts_ms,device_ns\n", text)
        self.assertEqual(3, self.summary["timeline_frames"])
        self.assertEqual(BASE_NS, self.summary["timeline_base"])

    def test_the_first_device_ns_is_the_base_and_the_last_row_is_the_last_pts(self):
        line = (self.output / "screen-20260101-120000.frames.csv").read_text(
            encoding="utf-8").strip().splitlines()[-1]
        self.assertEqual("2,3000,%d" % (BASE_NS + 3_000_000_000), line)
        first = (self.output / "screen-20260101-120000.frames.csv").read_text(
            encoding="utf-8").strip().splitlines()[-3]
        self.assertEqual("0,0,%d" % BASE_NS, first)

    def test_the_sidecar_maps_a_device_ns_to_the_nearest_frame(self):
        sidecar = self.output / "screen-20260101-120000.frames.csv"
        timeline = client.read_timeline(sidecar)
        self.assertEqual(BASE_NS, timeline.recording_from_ns)
        self.assertEqual(0, timeline.nearest(BASE_NS).number)
        self.assertEqual(1, timeline.nearest(BASE_NS + 99_000_000).number)
        self.assertEqual(2, timeline.nearest(BASE_NS + 2_500_000_000).number)

    def test_a_second_finalisation_replaces_the_sidecar_whole(self):
        self.assertEqual(1, self.summary["timeline_replaced"])
        text = (self.output / "screen-20260101-130000.frames.csv").read_text(
            encoding="utf-8")
        rows = [row for row in text.splitlines() if row and not row.startswith("#")]
        self.assertEqual(["number,pts_ms,device_ns",
                          "0,0,%d" % BASE_NS,
                          "1,1000,%d" % (BASE_NS + 1_000_000_000)], rows)

    def test_the_recording_docs_describe_the_seed_and_unknown_base(self):
        text = APP_DOC.read_text(encoding="utf-8")
        self.assertIn("seeds", text)
        self.assertIn("one-frame MP4", text)
        self.assertIn("recording_from_ns_state=unknown", text)
        self.assertIn("reason=no_composited_frame", text)
        self.assertNotIn("A still screen records as a still video", text)


if __name__ == "__main__":
    unittest.main()
