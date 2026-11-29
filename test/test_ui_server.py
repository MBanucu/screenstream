#!/usr/bin/env python3
"""Host-side checks for the live UI stream on 7102.

No Android and no phone: the framing, the server and its fan-out are plain
``java.*``, so a small Java probe binds a real loopback port, attaches two
clients, replays history, starves a client and stalls another. This test parses
the frames the probe wrote with ``struct`` and checks the backpressure summary,
so the Java encoder cannot agree only with itself.
"""

import json
import shutil
import struct
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_SOURCES = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui"
PROBE = (ROOT / "test" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui"
         / "UiServerProbe.java")

# The Android-free half of the package. UiService and UI are compiled by the
# Android build, not here; the socket and framing tests must not need android.jar.
PURE_UI = ("UiFormat.java", "UiNode.java", "UiSnapshot.java", "XmlEncoder.java",
           "JsonEncoder.java", "TextEncoder.java", "UiEncoders.java", "UiEvent.java",
           "UiEventRing.java", "UiWire.java", "UiServer.java", "UiClient.java")

HEADER = struct.Struct(">4sHHQQQIII")
FORMATS = {"snapshot-xml.bin": (0, "xml"), "snapshot-json.bin": (1, "json"),
           "snapshot-text.bin": (2, "text")}


class UiServerTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the UI server probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-ui-server-")
        base = Path(cls.tmp.name)
        cls.classes = base / "classes"
        cls.output = base / "out"
        cls.classes.mkdir()
        cls.output.mkdir()
        sources = [str(UI_SOURCES / name) for name in PURE_UI]
        sources.append(str(PROBE))
        compile_run = subprocess.run(
            [cls.javac, "--release", "17", "-d", str(cls.classes), *sources],
            capture_output=True, text=True)
        if compile_run.returncode != 0:
            raise AssertionError("javac failed:\n" + compile_run.stdout + compile_run.stderr)
        cls.probe = subprocess.run(
            [cls.java, "-cp", str(cls.classes),
             "io.github.mbanucu.screenstream.ui.UiServerProbe", str(cls.output)],
            capture_output=True, text=True, timeout=30)
        if cls.probe.returncode != 0:
            raise AssertionError("probe failed:\n" + cls.probe.stdout + cls.probe.stderr)
        cls.frames = cls.output / "frames"
        cls.summary = {}
        for line in (cls.output / "summary.txt").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                cls.summary[key] = value

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def test_probe_says_what_it_checked(self):
        self.assertIn("framing, fan-out, history, backpressure", self.probe.stdout)

    def test_the_header_is_the_documented_44_bytes(self):
        self.assertEqual("44", self.summary["header_bytes"])
        self.assertEqual(44, HEADER.size)
        self.assertEqual("1", self.summary["version"])
        for name, (code, _) in FORMATS.items():
            self.assertEqual(str(code), self.summary[
                "snapshot_%s_format" % name.split("-")[1].split(".")[0]])

    def test_each_snapshot_kind_has_the_header_and_payload_ui_writes(self):
        for name, (code, wire) in FORMATS.items():
            data = (self.frames / name).read_bytes()
            magic, version, flags, device_ns, event_ms, revision, fmt, kind, length = \
                HEADER.unpack_from(data)
            self.assertEqual(b"SSUI", magic)
            self.assertEqual(1, version)
            self.assertEqual(1, flags, "a snapshot sets the snapshot flag")
            self.assertEqual(97123456789012, device_ns)
            self.assertEqual(97123456, event_ms)
            self.assertEqual(41, revision)
            self.assertEqual(code, fmt)
            self.assertEqual(0, kind, "a snapshot has no accessibility type")
            payload = data[44:]
            self.assertEqual(length, len(payload))
            self.assertEqual(44 + length, len(data))
            if wire == "json":
                tree = json.loads(payload)
                self.assertEqual(41, tree["revision"])
                self.assertEqual("json", tree["format"])
                self.assertEqual("Hello from the probe",
                                 tree["root"]["children"][0]["text"])
            elif wire == "xml":
                tree = ET.fromstring(payload)
                self.assertEqual("hierarchy", tree.tag)
                self.assertEqual("Hello from the probe",
                                 tree.find("node").find("node").get("text"))
            else:
                self.assertEqual("Hello from the probe\n", payload.decode("utf-8"))

    def test_an_event_is_the_same_json_line_with_its_type_and_revision(self):
        data = (self.frames / "event.bin").read_bytes()
        magic, version, flags, device_ns, event_ms, revision, fmt, kind, length = \
            HEADER.unpack_from(data)
        self.assertEqual(b"SSUI", magic)
        self.assertEqual(1, version)
        self.assertEqual(2, flags, "an event sets the event flag")
        self.assertEqual(3, fmt, "event-json is format 3")
        self.assertEqual(2048, kind)
        self.assertEqual(41, revision)
        self.assertEqual(len(data) - 44, length)
        event = json.loads(data[44:])
        self.assertEqual(2048, event["type"])
        self.assertEqual("TYPE_WINDOW_CONTENT_CHANGED", event["type_name"])
        self.assertEqual(41, event["snapshot"])
        self.assertEqual(97123456789100, device_ns)
        self.assertEqual(97123457, event_ms)

    def test_a_wrong_magic_or_version_is_refused_with_a_sentence(self):
        self.assertIn("not a UI frame", self.summary["wrong_magic"])
        self.assertIn("SSUI", self.summary["wrong_magic"])
        self.assertIn("version 2", self.summary["wrong_version"])
        self.assertIn("not supported", self.summary["wrong_version"])

    def test_two_clients_see_the_same_revision_and_event_sequence(self):
        self.assertEqual("ok", self.summary["fanout"])
        self.assertEqual("2", self.summary["fanout_clients"])

    def test_attach_replays_the_requested_history_newest_last(self):
        self.assertEqual("ok", self.summary["history"])

    def test_the_event_queue_is_bounded_and_counts_what_it_drops(self):
        self.assertGreater(int(self.summary["event_dropped"]), 0)

    def test_a_slow_client_skips_to_the_newest_snapshot_and_counts_drops(self):
        self.assertEqual("40", self.summary["slow_newest_revision"])
        self.assertGreater(int(self.summary["slow_dropped"]), 0)

    def test_a_client_that_never_reads_is_disconnected_with_its_drop_count(self):
        self.assertEqual("true", self.summary["stalled_disconnected"])
        self.assertIn("stopped reading", self.summary["stalled_log"])
        self.assertIn("dropped=", self.summary["stalled_log"])


if __name__ == "__main__":
    unittest.main()
