#!/usr/bin/env python3
"""Offline checks for the recording's frame sidecar and nearest-frame lookup.

The CSV is built here, not on a phone: parsing, the header metadata and the
choice between two equally close frames are deterministic, and no ffprobe is
involved.
"""

import io
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(HERE))

import screenstream_client as client  # noqa: E402

BASE = 96_062_113_747_000
CSV = """\
# screenstream frame timeline
# recording_from_ns=96062113747000
# timescale=90000
number,pts_ms,device_ns
0,0,96062113747000
1,99,96062212747000
2,3000,96065113747000
"""


class ReadTimelineTests(unittest.TestCase):
    def test_header_metadata_and_rows_are_read(self):
        timeline = client.read_timeline(CSV)
        self.assertEqual(BASE, timeline.recording_from_ns)
        self.assertEqual(90000, timeline.timescale)
        self.assertEqual(3, len(timeline.frames))
        self.assertEqual(client.FramePoint(0, 0, BASE), timeline.frames[0])
        self.assertEqual(client.FramePoint(2, 3000, BASE + 3_000_000_000),
                         timeline.frames[-1])

    def test_a_path_bytes_and_a_file_object_are_the_same(self):
        from_path = None
        with tempfile.TemporaryDirectory(prefix="screenstream-timeline-") as tmp:
            path = Path(tmp) / "screen.frames.csv"
            path.write_text(CSV, encoding="utf-8")
            from_path = client.read_timeline(path)
        from_bytes = client.read_timeline(CSV.encode("utf-8"))
        from_text = client.read_timeline(io.StringIO(CSV))
        self.assertEqual(from_path, from_bytes)
        self.assertEqual(from_bytes, from_text)

    def test_columns_may_be_in_another_order(self):
        text = ("# recording_from_ns=5\n"
                "device_ns,number,pts_ms\n"
                "5007,3,7\n")
        timeline = client.read_timeline(text)
        self.assertEqual(client.FramePoint(3, 7, 5007), timeline.frames[0])

    def test_a_malformed_row_names_its_line(self):
        text = "number,pts_ms,device_ns\n0,0,1\n1,nope,2\n"
        with self.assertRaises(ValueError) as caught:
            client.read_timeline(text)
        self.assertIn("line 3", str(caught.exception))

    def test_a_file_without_a_header_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            client.read_timeline("# recording_from_ns=1\n")
        self.assertIn("no header", str(caught.exception))

    def test_a_header_without_the_three_columns_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            client.read_timeline("number,pts_ms\n0,0\n")
        self.assertIn("device_ns", str(caught.exception))


class NearestFrameTests(unittest.TestCase):
    def setUp(self):
        self.timeline = client.read_timeline(CSV)

    def test_an_exact_device_ns_returns_that_frame(self):
        self.assertEqual(1, self.timeline.nearest(BASE + 99_000_000).number)

    def test_a_time_between_two_frames_returns_the_closer_one(self):
        self.assertEqual(1, self.timeline.nearest(BASE + 90_000_000).number)
        self.assertEqual(2, self.timeline.nearest(BASE + 2_000_000_000).number)

    def test_a_tie_goes_to_the_earlier_frame(self):
        # Exactly between row 0 (0 ms) and row 1 (99 ms).
        self.assertEqual(0, self.timeline.nearest(BASE + 49_500_000).number)

    def test_a_time_before_the_first_frame_returns_the_first(self):
        self.assertEqual(0, self.timeline.nearest(BASE - 10**12).number)

    def test_a_time_after_the_last_frame_returns_the_last(self):
        self.assertEqual(2, self.timeline.nearest(BASE + 10**12).number)

    def test_an_empty_timeline_has_no_nearest_frame(self):
        empty = client.read_timeline(
            "# recording_from_ns=1\nnumber,pts_ms,device_ns\n")
        self.assertIsNone(empty.nearest(1))
        self.assertIsNotNone(client.nearest_frame(CSV, 1))

    def test_the_module_helper_reads_a_path_and_a_frame_list(self):
        with tempfile.TemporaryDirectory(prefix="screenstream-timeline-") as tmp:
            path = Path(tmp) / "screen.frames.csv"
            path.write_text(CSV, encoding="utf-8")
            self.assertEqual(0, client.nearest_frame(path, BASE).number)
        self.assertEqual(1, client.nearest_frame(self.timeline.frames,
                                                 BASE + 99_000_000).number)


if __name__ == "__main__":
    unittest.main()
