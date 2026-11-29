#!/usr/bin/env python3
"""Host-side checks for recorded UI runs.

No phone and no Android: ``UiRecorder`` and the recording half of ``UiMethods``
are plain ``java.*``, so a small Java probe writes real directories with a fake
clock and a fake source. This test then reads them the way a harness would:
every ``index.csv`` row joins to a file, ``events.ndjson`` parses line by line
(and tolerates a partial last line), ``latest`` matches the newest snapshot, and
the ceiling and truncation behaviour are visible in the artifacts.
"""

import json
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_SOURCES = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui"
CONTROL_SOURCES = ROOT / "android-control-surface" / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "control"
PROBE = (ROOT / "test" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui"
         / "UiRecordProbe.java")
CONTRACT = ROOT / "docs" / "control-surface.md"
APP_DOC = ROOT / "docs" / "app.md"

# The Android-free half of both modules. UiService and UI need android.jar and
# are compiled by the Android build, not here.
PURE_UI = ("UiFormat.java", "UiTrigger.java", "UiNode.java", "UiSnapshot.java",
           "XmlEncoder.java", "JsonEncoder.java", "TextEncoder.java",
           "UiEncoders.java", "UiEvent.java", "UiEventRing.java", "UiFiles.java",
           "UiRecorder.java", "UiMethods.java", "UiWire.java", "UiServer.java",
           "UiAction.java", "UiSelector.java", "UiInstruction.java", "UiSequence.java",
           "UiOutcome.java", "UiGestureGate.java", "UiSequenceRunner.java",
           "UiClient.java")
PURE_CONTROL = ("Args.java", "Reply.java", "ControlContract.java")

INDEX_HEADER = "n,device_ns,wall_ms,revision,trigger,bytes,format"
TRIGGERS = {"change", "request", "start", "clock"}


def index_rows(directory: Path):
    """The complete rows of an index, skipping a partial last line."""
    rows = []
    text = (directory / "index.csv").read_text(encoding="utf-8")
    lines = text.splitlines()
    assert lines[0] == INDEX_HEADER
    for line in lines[1:]:
        parts = line.split(",")
        if len(parts) != 7:
            # The killed-process test leaves exactly one such line on purpose.
            continue
        rows.append({
            "n": int(parts[0]), "device_ns": int(parts[1]),
            "wall_ms": int(parts[2]), "revision": int(parts[3]),
            "trigger": parts[4], "bytes": int(parts[5]), "format": parts[6],
        })
    return rows


def event_lines(directory: Path):
    """Parse an NDJSON file, dropping the partial last line a kill leaves."""
    events = []
    for line in (directory / "events.ndjson").read_text(encoding="utf-8").splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            continue
    return events


class UiRecordTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the UI record probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-ui-record-")
        base = Path(cls.tmp.name)
        cls.classes = base / "classes"
        cls.output = base / "out"
        cls.classes.mkdir()
        cls.output.mkdir()
        sources = [str(UI_SOURCES / name) for name in PURE_UI]
        sources += [str(CONTROL_SOURCES / name) for name in PURE_CONTROL]
        sources.append(str(PROBE))
        compile_run = subprocess.run(
            [cls.javac, "--release", "17", "-d", str(cls.classes), *sources],
            capture_output=True, text=True)
        if compile_run.returncode != 0:
            raise AssertionError("javac failed:\n" + compile_run.stdout + compile_run.stderr)
        cls.probe = subprocess.run(
            [cls.java, "-cp", str(cls.classes),
             "io.github.mbanucu.screenstream.ui.UiRecordProbe", str(cls.output)],
            capture_output=True, text=True, timeout=60)
        if cls.probe.returncode != 0:
            raise AssertionError("probe failed:\n" + cls.probe.stdout + cls.probe.stderr)
        cls.summary = {}
        for line in (cls.output / "summary.txt").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.summary[key] = value

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def directory(self, key):
        return Path(self.summary[key])

    def test_probe_says_what_it_checked(self):
        self.assertIn("index, events, atomic latest", self.probe.stdout)
        self.assertIn("ceiling, truncation/continuation", self.probe.stdout)
        self.assertIn("ui_record/ui_clear/ui_marker", self.probe.stdout)
        self.assertIn("actions.jsonl", self.probe.stdout)

    def test_the_index_header_and_rows_are_the_documented_shape(self):
        rows = index_rows(self.directory("writer_dir"))
        self.assertEqual(2, len(rows))
        self.assertEqual([1, 2], [row["n"] for row in rows])
        self.assertEqual([41, 42], [row["revision"] for row in rows])
        self.assertEqual(["start", "change"], [row["trigger"] for row in rows])
        self.assertTrue(all(row["trigger"] in TRIGGERS for row in rows))
        self.assertEqual([97123456789012, 97123456800000],
                         [row["device_ns"] for row in rows])
        self.assertTrue(all(row["format"] == "json" for row in rows))
        self.assertTrue(all(row["wall_ms"] > 0 for row in rows))

    def test_every_index_row_joins_to_a_file_of_its_size(self):
        directory = self.directory("writer_dir")
        for row in index_rows(directory):
            path = directory / ("ui-%05d.json" % row["n"])
            self.assertTrue(path.is_file(), "index row has no file: %s" % path)
            self.assertEqual(row["bytes"], path.stat().st_size)
            json.loads(path.read_text(encoding="utf-8"))

    def test_latest_is_the_newest_snapshot_and_never_a_temporary(self):
        directory = self.directory("writer_dir")
        newest = directory / "ui-00002.json"
        self.assertEqual(newest.read_bytes(), (directory / "latest.json").read_bytes())
        leftovers = [name.name for name in directory.iterdir()
                     if name.name.endswith(".tmp")]
        self.assertEqual([], leftovers)

    def test_the_recording_directory_keeps_the_group_bits_adb_pull_needs(self):
        # UiRecorder used to chmod the directory to 0700, which closed the only
        # door adb shell has: it is in ext_data_rw, like the parent files dir.
        for key in ("writer_dir", "all_dir", "ceiling_dir"):
            mode = self.directory(key).stat().st_mode & 0o777
            self.assertEqual(0o050, mode & 0o050,
                             "%s is %o; group read/execute are gone" % (key, mode))
        # The writer was handed an existing 0770 directory and did not narrow it.
        self.assertEqual(0o770, self.directory("writer_dir").stat().st_mode & 0o777)
        self.assertEqual("rwxrwx---", self.summary["writer_dir_mode"])

    def test_the_event_line_is_the_wire_payload(self):
        directory = self.directory("writer_dir")
        expected = (self.output / "writer" / "expected-event.ndjson").read_bytes()
        self.assertEqual(expected, (directory / "events.ndjson").read_bytes())
        lines = (directory / "events.ndjson").read_text(encoding="utf-8").splitlines()
        self.assertEqual(1, len(lines))
        event = json.loads(lines[0])
        self.assertEqual(
            ["v", "n", "device_ns", "event_time_ms", "type", "type_name",
             "package", "class", "content_change_types", "window_id", "snapshot"],
            list(event))
        self.assertEqual(1, event["v"])
        self.assertEqual(2048, event["type"])
        self.assertEqual("TYPE_WINDOW_CONTENT_CHANGED", event["type_name"])
        self.assertEqual("com.example", event["package"])
        self.assertEqual(["CONTENT_CHANGE_TYPE_SUBTREE"], event["content_change_types"])
        self.assertEqual(7, event["window_id"])
        self.assertEqual(42, event["snapshot"])
        revisions = {row["revision"] for row in index_rows(directory)}
        self.assertIn(event["snapshot"], revisions,
                      "the event names a revision with no index row")

    def test_a_recorded_snapshot_is_redacted_in_every_encoding(self):
        for key in ("writer_dir", "all_dir"):
            directory = self.directory(key)
            for path in directory.iterdir():
                if path.is_file():
                    self.assertNotIn("hunter2", path.read_text(encoding="utf-8"),
                                     "%s leaked the password" % path)
        json_tree = json.loads((self.directory("writer_dir") / "ui-00001.json")
                               .read_text(encoding="utf-8"))
        pin = next(node for node in json_tree["root"]["children"]
                   if node["id"] == "com.example:id/pin")
        self.assertTrue(pin["password"])
        self.assertEqual("", pin["text"])
        self.assertEqual("", pin["desc"])

        xml_root = ET.fromstring((self.directory("all_dir") / "ui-00001.xml")
                                 .read_text(encoding="utf-8"))
        xml_pin = next(element for element in xml_root.iter("node")
                       if element.get("resource-id") == "com.example:id/pin")
        self.assertEqual("", xml_pin.get("text"))
        self.assertEqual("", xml_pin.get("content-desc"))
        text = (self.directory("all_dir") / "ui-00001.txt").read_text(encoding="utf-8")
        self.assertNotIn("hunter2", text)
        self.assertIn("Hello", text)

    def test_all_writes_three_files_one_row_and_every_latest(self):
        directory = self.directory("all_dir")
        rows = index_rows(directory)
        self.assertEqual(1, len(rows))
        row = rows[0]
        self.assertEqual("all", row["format"])
        sizes = 0
        for ext in ("xml", "json", "txt"):
            snapshot = directory / ("ui-%05d.%s" % (row["n"], ext))
            latest = directory / ("latest.%s" % ext)
            self.assertTrue(snapshot.is_file(), "no %s file" % ext)
            self.assertEqual(snapshot.read_bytes(), latest.read_bytes())
            sizes += snapshot.stat().st_size
        self.assertEqual(row["bytes"], sizes)

    def test_continuing_without_truncate_appends_instead_of_overwriting(self):
        directory = self.directory("continued_dir")
        rows = index_rows(directory)
        self.assertEqual([1, 2], [row["n"] for row in rows])
        self.assertEqual(["start", "request"], [row["trigger"] for row in rows])
        for row in rows:
            self.assertTrue((directory / ("ui-%05d.json" % row["n"])).is_file())

    def test_truncate_deletes_the_old_run_and_starts_at_one(self):
        directory = self.directory("truncated_dir")
        rows = index_rows(directory)
        self.assertEqual(1, len(rows))
        self.assertEqual(1, rows[0]["n"])
        self.assertEqual("clock", rows[0]["trigger"])
        self.assertEqual("text", rows[0]["format"])
        self.assertTrue((directory / "ui-00001.txt").is_file())
        self.assertEqual([], list(directory.glob("ui-00002.*")))
        self.assertEqual((directory / "ui-00001.txt").read_bytes(),
                         (directory / "latest.txt").read_bytes())

    def test_the_ceiling_stops_recording_and_every_row_still_has_a_file(self):
        directory = self.directory("ceiling_dir")
        self.assertEqual("ceiling", self.summary["ceiling_why"])
        self.assertLessEqual(int(self.summary["ceiling_bytes"]),
                             int(self.summary["ceiling_max"]))
        rows = index_rows(directory)
        self.assertGreater(len(rows), 0)
        for row in rows:
            path = directory / ("ui-%05d.json" % row["n"])
            self.assertTrue(path.is_file(), "a ceiling row lost its file")
            self.assertEqual(row["bytes"], path.stat().st_size)

    def test_a_killed_process_leaves_a_readable_index_and_event_log(self):
        directory = self.directory("killed_dir")
        text = (directory / "index.csv").read_text(encoding="utf-8")
        self.assertIn("9,999,9", text)
        rows = index_rows(directory)
        self.assertEqual([1, 8], [row["n"] for row in rows])
        self.assertTrue((directory / "ui-00001.json").is_file())
        self.assertTrue((directory / "ui-00008.json").is_file())
        # The orphan from the killed run was not reused or deleted.
        self.assertTrue((directory / "ui-00007.json").is_file())
        events = event_lines(directory)
        self.assertEqual(77, events[-1]["snapshot"])
        self.assertEqual(1, events[-1]["n"])
        revisions = {row["revision"] for row in rows}
        for event in events:
            snapshot = event.get("snapshot")
            self.assertTrue(snapshot is None or snapshot in revisions,
                            "event snapshot %r has no index row" % snapshot)

    def test_the_action_log_is_written_by_the_recorder_thread(self):
        directory = self.directory("actions_dir")
        self.assertEqual("2", self.summary["actions_written"])
        lines = [line for line in (directory / "actions.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line]
        self.assertEqual(2, len(lines))
        first, second = (json.loads(line) for line in lines)
        self.assertEqual(["start_ns", "end_ns", "kind", "detail"], list(first))
        self.assertEqual("tap", first["kind"])
        self.assertEqual("tap 540 1200", first["detail"])
        self.assertEqual(97123456789012, first["start_ns"])
        self.assertEqual(97123456789062, first["end_ns"])
        self.assertEqual("expect", second["kind"])
        self.assertEqual("expect text=Done — failed", second["detail"])

    def test_an_action_with_no_recording_still_lands_in_the_ui_directory(self):
        directory = self.directory("standalone_dir")
        lines = [line for line in (directory / "actions.jsonl")
                 .read_text(encoding="utf-8").splitlines() if line]
        self.assertEqual(1, len(lines))
        action = json.loads(lines[0])
        self.assertEqual(["start_ns", "end_ns", "kind", "detail"], list(action))
        self.assertEqual("back", action["kind"])
        self.assertEqual("back", action["detail"])

    def test_the_control_method_reports_and_names_the_run(self):
        self.assertTrue(self.summary["record_path"].endswith("/control/files/ui"))
        status = self.summary["record_status"]
        self.assertIn("record=on", status)
        self.assertIn("record_n=3", status)
        self.assertIn("record_why=-", status)
        first = (self.output / "control" / "index-first.csv").read_text(encoding="utf-8")
        rows = []
        for line in first.splitlines()[1:]:
            parts = line.split(",")
            if len(parts) == 7:
                rows.append(parts[4])
        self.assertEqual(["start", "request", "clock"], rows)
        self.assertEqual("state=ok | device_ns=97123456789012 | revision=41 | n=3",
                         self.summary["marker"])

    def test_the_ceiling_reason_reaches_status(self):
        status = self.summary["ceiling_status"]
        self.assertIn("record=off", status)
        self.assertIn("record_why=ceiling", status)

    def test_ui_clear_removes_the_directory_and_status_forgets_it(self):
        self.assertFalse(Path(self.summary["control_dir"]).exists())
        self.assertEqual("state=ok | path=%s | deleted=0" % self.summary["control_dir"],
                         self.summary["clear_empty"])
        self.assertIn("record_path=-", self.summary["after_clear"])

    def test_the_docs_name_the_recording_layout_and_methods(self):
        contract = CONTRACT.read_text(encoding="utf-8")
        for method in ("ui_record", "ui_clear", "ui_marker", "ui_tap", "ui_swipe",
                       "ui_sequence"):
            self.assertIn("| `%s` |" % method, contract)
        app = APP_DOC.read_text(encoding="utf-8")
        self.assertIn("index.csv", app)
        self.assertIn("events.ndjson", app)
        self.assertIn("actions.jsonl", app)
        self.assertIn("start_ns", app)
        self.assertIn('adb pull "/sdcard/Android/data/$PKG/files/ui"', app)
        self.assertIn("--method ui_record", app)
        self.assertNotIn("owner-only", app)
        self.assertIn("ext_data_rw", app)
        self.assertIn("Android 11", app)


if __name__ == "__main__":
    unittest.main()
