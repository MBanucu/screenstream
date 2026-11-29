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
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream"
PURE = ("RecordingClock.java", "RecordingReport.java")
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

    def test_the_recording_docs_describe_the_seed_and_unknown_base(self):
        text = APP_DOC.read_text(encoding="utf-8")
        self.assertIn("seeds", text)
        self.assertIn("one-frame MP4", text)
        self.assertIn("recording_from_ns_state=unknown", text)
        self.assertIn("reason=no_composited_frame", text)
        self.assertNotIn("A still screen records as a still video", text)


if __name__ == "__main__":
    unittest.main()
