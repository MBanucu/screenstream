#!/usr/bin/env python3
"""Host-side checks for the one-shot UI control methods.

No phone: ``UiMethods``, the event ring, the event line and the atomic writer
are plain ``java.*`` (the Android provider only supplies directories and a live
source), so a small Java probe drives them with a fake source and a temporary
directory. This test compiles that probe and then reads the artifacts it leaves
behind, so the assertions are about what a caller actually gets.

The Java probe checks the exact replies; this file parses the snapshot files and
the event lines as a consumer would, which is the half that would catch an
encoder or escaping change.
"""

import json
import re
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
         / "UiControlProbe.java")
PROVIDER = (ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu"
            / "screenstream" / "ControlProvider.java")
CONTRACT = ROOT / "docs" / "control-surface.md"

# The Android-free half of both modules. UiService and UI need android.jar and
# are compiled by the Android build, not here.
PURE_UI = ("UiFormat.java", "UiTrigger.java", "UiNode.java", "UiSnapshot.java",
           "XmlEncoder.java",
           "JsonEncoder.java", "TextEncoder.java", "UiEncoders.java", "UiEvent.java",
           "UiEventRing.java", "UiFiles.java", "UiRecorder.java", "UiMethods.java",
           "UiAction.java", "UiSelector.java", "UiInstruction.java", "UiSequence.java",
           "UiOutcome.java", "UiGestureGate.java", "UiSequenceRunner.java",
           "UiWire.java", "UiServer.java", "UiClient.java")
PURE_CONTROL = ("Args.java", "Reply.java", "ControlContract.java")

EVENT_KEYS = {
    "v", "n", "device_ns", "event_time_ms", "type", "type_name", "package",
    "class", "content_change_types", "window_id", "snapshot",
}


class UiControlTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the UI control probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-ui-control-")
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
             "io.github.mbanucu.screenstream.ui.UiControlProbe", str(cls.output)],
            capture_output=True, text=True)
        if cls.probe.returncode != 0:
            raise AssertionError("probe failed:\n" + cls.probe.stdout + cls.probe.stderr)
        cls.files = cls.output / "app" / "files"
        cls.xml_text = (cls.files / "ui" / "snapshot.xml").read_text(encoding="utf-8")
        cls.json_text = (cls.files / "ui" / "snapshot.json").read_text(encoding="utf-8")
        cls.text = (cls.files / "ui" / "snapshot.txt").read_text(encoding="utf-8")
        cls.json = json.loads(cls.json_text)
        cls.xml = ET.fromstring(cls.xml_text)
        cls.events = [
            json.loads(line)
            for line in (cls.output / "events.ndjson").read_text(encoding="utf-8").splitlines()
            if line
        ]

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def test_probe_says_what_it_checked(self):
        self.assertIn("one-shot snapshots, events and atomic writes checked",
                      self.probe.stdout)

    def test_the_three_formats_describe_the_same_snapshot(self):
        self.assertEqual(41, self.json["revision"])
        self.assertEqual(97123456789012, self.json["device_ns"])
        self.assertEqual("app", self.json["window"])
        self.assertEqual("0", self.xml.get("rotation"))
        root = self.xml.find("node")
        self.assertIsNotNone(root)
        self.assertEqual("[0,0][1080,2400]", root.get("bounds"))
        self.assertEqual("Hello\n", self.text)

    def test_the_password_is_empty_in_the_written_snapshot(self):
        self.assertNotIn("hunter2", self.json_text)
        self.assertNotIn("hunter2", self.xml_text)
        self.assertNotIn("hunter2", self.text)
        pin = next(node for node in self.json["root"]["children"]
                   if node["id"] == "com.example:id/pin")
        self.assertTrue(pin["password"])
        self.assertEqual("", pin["text"])
        self.assertEqual("", pin["desc"])
        xml_pin = next(element for element in self.xml.iter("node")
                       if element.get("resource-id") == "com.example:id/pin")
        self.assertEqual("", xml_pin.get("text"))
        self.assertEqual("", xml_pin.get("content-desc"))

    def test_the_atomic_write_left_the_complete_file(self):
        self.assertEqual("half-rest", (self.files / "atomic.txt").read_text(encoding="utf-8"))
        self.assertFalse(list(self.files.rglob("*.tmp")), "a temporary file was left behind")

    def test_the_event_ring_is_bounded_and_newest_last(self):
        self.assertEqual(512, len(self.events))
        numbers = [event["n"] for event in self.events]
        self.assertEqual(sorted(numbers), numbers)
        self.assertEqual(89, numbers[0])
        self.assertEqual(600, numbers[-1])
        self.assertEqual("size=512\nnewest=600\n",
                         (self.output / "ring.txt").read_text(encoding="utf-8"))

    def test_every_event_line_has_the_wire_shape_and_no_view_text(self):
        for event in self.events:
            self.assertEqual(EVENT_KEYS, set(event))
            self.assertEqual(1, event["v"])
            self.assertIsInstance(event["type"], int)
            self.assertEqual("TYPE_WINDOW_CONTENT_CHANGED", event["type_name"])
            self.assertEqual("com.example", event["package"])
            self.assertEqual("android.widget.FrameLayout", event["class"])
            self.assertEqual(["CONTENT_CHANGE_TYPE_SUBTREE"],
                             event["content_change_types"])
            self.assertEqual(7, event["window_id"])
            self.assertNotIn("text", event)
            self.assertNotIn("desc", event)
            self.assertNotIn("hunter2", json.dumps(event))
            self.assertTrue(event["snapshot"] is None or isinstance(event["snapshot"], int))

    def test_a_snapshot_revision_is_attached_only_to_the_event_that_caused_it(self):
        revisions = [event["snapshot"] for event in self.events]
        self.assertIn(None, revisions)
        self.assertIn(109, revisions)
        self.assertIn(151, revisions)
        # The first retained record (n=89) arrived while a read was pending, so
        # it was coalesced; the next tenth event names the revision.
        self.assertIsNone(revisions[0])
        self.assertEqual(109, revisions[2])

    def test_the_default_path_is_under_the_app_files_directory(self):
        self.assertTrue((self.files / "ui" / "snapshot.xml").is_file())
        self.assertTrue((self.files / "ui" / "snapshot.json").is_file())
        self.assertTrue((self.files / "ui" / "snapshot.txt").is_file())
        self.assertTrue((self.files / "custom" / "screen.json").is_file())

    def test_the_provider_usage_and_the_contract_table_name_the_ui_methods(self):
        source = PROVIDER.read_text(encoding="utf-8")
        usage = re.search(r'protected String usage\(\)\s*\{\s*return "([^"]+)";',
                          source, re.S)
        self.assertIsNotNone(usage, "no usage() string in ControlProvider")
        contract = CONTRACT.read_text(encoding="utf-8")
        for method in ("ui", "ui_events", "ui_status", "ui_start", "ui_stop"):
            self.assertIn(method, usage.group(1))
            self.assertIn("| `%s` |" % method, contract)


if __name__ == "__main__":
    unittest.main()
