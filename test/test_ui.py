#!/usr/bin/env python3
"""Host-side checks for the UI model and its three encoders.

No device, no emulator and no Android SDK: the model and the encoders are plain
``java.*``, so a small Java probe builds a tree and writes the three renderings.
This test compiles that probe with the JDK the build already needs, parses the
XML back with ElementTree, and compares all three formats against the same tree.

The password node is the important one: its text and description are empty in
the model and in every rendering, and the ``password`` flag is still there.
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
PROBE = ROOT / "test" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui" / "UiEncoderProbe.java"

# The Android-free half of the package. UiService and UI are compiled by the
# Android build, not here; a test that needed android.jar would not be hermetic.
PURE = ("UiFormat.java", "UiNode.java", "UiSnapshot.java", "XmlEncoder.java",
        "JsonEncoder.java", "TextEncoder.java")

BOUNDS = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")


def parse_bounds(value):
    match = BOUNDS.match(value)
    if not match:
        raise AssertionError("not a uiautomator bounds value: %r" % value)
    return tuple(int(part) for part in match.groups())


def xml_node(element):
    """One XML node as the same dictionary shape the JSON uses."""
    return {
        "id": element.get("resource-id", ""),
        "class": element.get("class", ""),
        "package": element.get("package", ""),
        "text": element.get("text", ""),
        "desc": element.get("content-desc", ""),
        "bounds": parse_bounds(element.get("bounds", "")),
        "password": element.get("password") == "true",
        "checkable": element.get("checkable") == "true",
        "checked": element.get("checked") == "true",
        "clickable": element.get("clickable") == "true",
        "long_clickable": element.get("long-clickable") == "true",
        "scrollable": element.get("scrollable") == "true",
        "focusable": element.get("focusable") == "true",
        "enabled": element.get("enabled") == "true",
        "selected": element.get("selected") == "true",
        "focused": element.get("focused") == "true",
        "children": [xml_node(child) for child in element.findall("node")],
    }


def json_node(node):
    """The JSON half, reduced to the fields both formats carry."""
    return {
        "id": node["id"],
        "class": node["class"],
        "package": node["package"],
        "text": node["text"],
        "desc": node["desc"],
        "bounds": tuple(node["bounds"]),
        "password": node["password"],
        "checkable": node["checkable"],
        "checked": node["checked"],
        "clickable": node["clickable"],
        "long_clickable": node["long_clickable"],
        "scrollable": node["scrollable"],
        "focusable": node["focusable"],
        "enabled": node["enabled"],
        "selected": node["selected"],
        "focused": node["focused"],
        "children": [json_node(child) for child in node["children"]],
    }


def text_lines(node):
    """The text rendering's line for each node, derived from the JSON tree."""
    lines = []
    line = node["text"] if node["text"].strip() else node["desc"]
    if line.strip():
        lines.append(line.replace("\r", " ").replace("\n", " "))
    for child in node["children"]:
        lines.extend(text_lines(child))
    return lines


def walk(node):
    yield node
    for child in node["children"]:
        yield from walk(child)


class UiEncoderTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the UI encoder probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-ui-")
        base = Path(cls.tmp.name)
        cls.classes = base / "classes"
        cls.output = base / "out"
        cls.classes.mkdir()
        cls.output.mkdir()
        sources = [str(UI_SOURCES / name) for name in PURE]
        sources.append(str(PROBE))
        compile_run = subprocess.run(
            [cls.javac, "--release", "17", "-d", str(cls.classes), *sources],
            capture_output=True, text=True)
        if compile_run.returncode != 0:
            raise AssertionError("javac failed:\n" + compile_run.stdout + compile_run.stderr)
        cls.probe = subprocess.run(
            [cls.java, "-cp", str(cls.classes),
             "io.github.mbanucu.screenstream.ui.UiEncoderProbe", str(cls.output)],
            capture_output=True, text=True)
        if cls.probe.returncode != 0:
            raise AssertionError("probe failed:\n" + cls.probe.stdout + cls.probe.stderr)
        cls.xml_text = (cls.output / "snapshot.xml").read_text(encoding="utf-8")
        cls.json_text = (cls.output / "snapshot.json").read_text(encoding="utf-8")
        cls.text = (cls.output / "snapshot.txt").read_text(encoding="utf-8")
        cls.json = json.loads(cls.json_text)
        cls.xml = ET.fromstring(cls.xml_text)

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def test_probe_says_what_it_built(self):
        self.assertIn("password redacted", self.probe.stdout)

    def test_xml_is_the_uiautomator_schema(self):
        self.assertEqual("hierarchy", self.xml.tag)
        self.assertEqual("1", self.xml.get("rotation"))
        root = self.xml.find("node")
        self.assertIsNotNone(root)
        self.assertEqual("0", root.get("index"))
        self.assertEqual(
            {"index", "text", "resource-id", "class", "package", "content-desc",
             "checkable", "checked", "clickable", "enabled", "focusable", "focused",
             "scrollable", "long-clickable", "password", "selected", "bounds"},
            set(root.attrib))
        self.assertEqual("[0,0][1080,2400]", root.get("bounds"))

    def test_xml_escapes_and_reads_back_exactly(self):
        title = next(node for node in walk(json_node(self.json["root"]))
                     if node["id"] == "com.example:id/title")
        self.assertEqual("Tom & Jerry <3 \"quoted\" 'single'", title["text"])
        self.assertIn("&amp;", self.xml_text)
        self.assertIn("&lt;", self.xml_text)
        self.assertIn("&quot;", self.xml_text)
        self.assertIn("&apos;", self.xml_text)

    def test_json_envelope(self):
        self.assertEqual(1, self.json["v"])
        self.assertEqual(41, self.json["revision"])
        self.assertEqual(97123456789012, self.json["device_ns"])
        self.assertEqual(97123456, self.json["event_time_ms"])
        self.assertEqual([1080, 2400], self.json["screen"])
        self.assertEqual(1, self.json["rotation"])
        self.assertEqual("com.example", self.json["package"])
        self.assertEqual("app", self.json["window"])
        self.assertEqual("json", self.json["format"])

    def test_json_bounds_are_integers(self):
        for node in walk(json_node(self.json["root"])):
            self.assertEqual(4, len(node["bounds"]))
            for value in node["bounds"]:
                self.assertIsInstance(value, int)

    def test_all_three_are_the_same_tree(self):
        self.assertEqual(json_node(self.json["root"]), xml_node(self.xml.find("node")))
        self.assertEqual(text_lines(self.json["root"]), self.text.splitlines())

    def test_index_is_the_sibling_position(self):
        for element in self.xml.iter("node"):
            for index, child in enumerate(element.findall("node")):
                self.assertEqual(str(index), child.get("index"))

    def test_password_is_empty_in_the_model_and_every_format(self):
        for output in (self.xml_text, self.json_text, self.text):
            self.assertNotIn("hunter2", output)
            self.assertNotIn("secret description", output)
        node = next(node for node in walk(json_node(self.json["root"]))
                    if node["id"] == "com.example:id/pin")
        self.assertTrue(node["password"])
        self.assertEqual("", node["text"])
        self.assertEqual("", node["desc"])
        xml_pin = next(element for element in self.xml.iter("node")
                       if element.get("resource-id") == "com.example:id/pin")
        self.assertEqual("true", xml_pin.get("password"))
        self.assertEqual("", xml_pin.get("text"))
        self.assertEqual("", xml_pin.get("content-desc"))

    def test_a_resource_id_survives_to_the_encoder_unchanged(self):
        # UiService.node() maps the id through text(getViewIdResourceName()).
        # This is the serializer half of that path: a real-looking resource id
        # in the model must appear byte-for-byte in both renderings, so a
        # gesture overload that captured the getter would show up here as a
        # missing id rather than only in a source grep.
        resource_id = "com.example:id/title"
        self.assertIn('resource-id="%s"' % resource_id, self.xml_text)
        self.assertIn('"id":"%s"' % resource_id, self.json_text)
        json_title = next(node for node in walk(json_node(self.json["root"]))
                          if node["id"] == resource_id)
        xml_title = next(element for element in self.xml.iter("node")
                         if element.get("resource-id") == resource_id)
        self.assertEqual(resource_id, json_title["id"])
        self.assertEqual(resource_id, xml_title.get("resource-id"))
        self.assertNotIn("no editable field has the input focus", self.xml_text)
        self.assertNotIn("no editable field has the input focus", self.json_text)

    def test_text_is_one_visible_value_per_line(self):
        self.assertEqual([
            "Tom & Jerry <3 \"quoted\" 'single'",
            "Search",
            "line one line two\tend",
            "Remember",
        ], self.text.splitlines())
        self.assertNotIn("  ", self.text)  # no indentation, though a value may contain spaces

    def test_a_blank_node_contributes_no_line(self):
        self.assertNotIn("spacer", self.text)


if __name__ == "__main__":
    unittest.main()
