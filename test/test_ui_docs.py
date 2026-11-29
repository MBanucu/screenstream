#!/usr/bin/env python3
"""The UI stream contract page, checked against the code it documents.

``docs/ui-stream.md`` is the consent, redaction and protocol contract for the
accessibility stream. This test greps it for the header's offsets and the
enable/restore commands, parses every worked example with the client's own
parser, and checks the page's relative links resolve. It needs no phone, no
Android and no JDK: the encoders' field names and the client are enough.

A changed offset, a renamed JSON key or a command line that stops matching the
test is a contract change, and the page and the code must change together.
"""

import json
import re
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "ui-stream.md"
APP_DOC = ROOT / "docs" / "app.md"
LIMITS_DOC = ROOT / "docs" / "limits.md"
APP_ACTIVITY = (ROOT / "app/src/main/java/io/github/mbanucu/screenstream/app"
                / "StreamUiActivity.java")
APP_MANIFEST = ROOT / "app" / "AndroidManifest.xml"
WIRE = ROOT / "src/main/java/io/github/mbanucu/screenstream/ui/UiWire.java"
UI_ROW = "UI stream (accessibility)"
sys.path.insert(0, str(ROOT / "client"))

import screenstream_client.ui as ui  # noqa: E402

HEADER_ROWS = [
    ("0", "4", "bytes", "magic"),
    ("4", "2", "u16", "version"),
    ("6", "2", "u16", "flags"),
    ("8", "8", "u64", "device_ns"),
    ("16", "8", "u64", "event_time_ms"),
    ("24", "8", "u64", "revision"),
    ("32", "4", "u32", "format"),
    ("36", "4", "u32", "type"),
    ("40", "4", "u32", "payload_length"),
]

NODE_KEYS = {
    "id", "class", "package", "text", "desc", "bounds", "password",
    "checkable", "checked", "clickable", "long_clickable", "scrollable",
    "focusable", "enabled", "selected", "focused", "editable", "children",
}
ENVELOPE_KEYS = {
    "v", "device_ns", "event_time_ms", "revision", "format", "screen",
    "rotation", "package", "window", "root",
}
EVENT_KEYS = {
    "v", "n", "device_ns", "event_time_ms", "type", "type_name", "package",
    "class", "content_change_types", "window_id", "snapshot",
}
XML_ATTRIBUTES = {
    "index", "text", "resource-id", "class", "package", "content-desc",
    "checkable", "checked", "clickable", "enabled", "focusable", "focused",
    "scrollable", "long-clickable", "password", "selected", "bounds",
}

COMMANDS = [
    "adb shell settings get secure enabled_accessibility_services",
    "adb shell settings get secure accessibility_enabled",
    'adb shell settings put secure enabled_accessibility_services "$SERVICE"',
    'adb shell settings put secure enabled_accessibility_services "$before_services:$SERVICE"',
    "adb shell settings put secure accessibility_enabled 1",
    "adb shell settings delete secure enabled_accessibility_services",
    'adb shell settings put secure enabled_accessibility_services "$before_services"',
    "adb shell settings delete secure accessibility_enabled",
    'adb shell settings put secure accessibility_enabled "$before_enabled"',
]


def page():
    return PAGE.read_text(encoding="utf-8")


def fenced(language):
    """The page's one worked example in a language, without its fences."""
    blocks = re.findall(r"```" + language + r"\n(.*?)```", page(), re.S)
    if len(blocks) != 1:
        raise AssertionError(
            "docs/ui-stream.md has %d %r examples; the test expects one"
            % (len(blocks), language))
    return blocks[0]


def header(format_code, flags, revision=42, type_code=0, length=0):
    return ui.Header(
        version=1, flags=flags, device_ns=97123500000000,
        event_time_ms=97123500, revision=revision, format=format_code,
        type=type_code, payload_length=length)


def walk_json(node):
    yield node
    for child in node.get("children") or ():
        yield from walk_json(child)


class UiStreamDocsTests(unittest.TestCase):

    def test_the_header_table_matches_the_wire(self):
        text = page()
        wire = WIRE.read_text(encoding="utf-8")

        rows = re.findall(
            r"^\| (\d+) \| (\d+) \| ([a-z0-9]+) \| `([a-z_]+)`", text, re.M)
        self.assertEqual(HEADER_ROWS, rows)
        self.assertIn("| 44 | ... | bytes | `payload` |", text)

        self.assertIn("public static final int HEADER_BYTES = 44;", wire)
        self.assertIn("public static final int VERSION = 1;", wire)
        self.assertIn("public static final byte[] MAGIC = {'S', 'S', 'U', 'I'};",
                      wire)
        self.assertIn("public static final int FLAG_SNAPSHOT = 1;", wire)
        self.assertIn("public static final int FLAG_EVENT = 1 << 1;", wire)
        for name, code in (("FORMAT_XML", 0), ("FORMAT_JSON", 1),
                           ("FORMAT_TEXT", 2), ("FORMAT_EVENT_JSON", 3)):
            self.assertIn("public static final int %s = %d;" % (name, code), wire)

        # The same nine rows are the Javadoc table the encoder follows.
        pre = re.search(r"<pre>(.*?)</pre>", wire, re.S)
        self.assertIsNotNone(pre)
        wire_rows = re.findall(
            r"^\s*\*?\s*(\d+)\s+(\d+)\s+(\w+)", pre.group(1), re.M)
        # The Javadoc spells the last one "payload length"; the header table
        # uses the field name the parsers carry.
        self.assertEqual(
            [("0", "4", "magic"), ("4", "2", "version"), ("6", "2", "flags"),
             ("8", "8", "device_ns"), ("16", "8", "event_time_ms"),
             ("24", "8", "revision"), ("32", "4", "format"),
             ("36", "4", "type"), ("40", "4", "payload")],
            wire_rows)

    def test_enabling_and_restoring_the_service(self):
        text = page()
        for command in COMMANDS:
            with self.subTest(command=command):
                self.assertIn(command, text)
        self.assertIn(
            "io.github.mbanucu.screenstream.app/io.github.mbanucu.screenstream.ui.UiService",
            text)
        flat = " ".join(text.split())
        self.assertIn("Settings → Accessibility → Screen stream UI", flat)

    def test_the_xml_example_is_the_uiautomator_schema(self):
        xml_text = fenced("xml")
        xml = ET.fromstring(xml_text)
        self.assertEqual("hierarchy", xml.tag)
        for element in xml.iter("node"):
            self.assertEqual(XML_ATTRIBUTES, set(element.attrib))

        snapshot = ui.Snapshot.from_payload(
            header(ui.FORMAT_XML, ui.FLAG_SNAPSHOT, revision=41),
            xml_text.encode("utf-8"))
        self.assertEqual("xml", snapshot.format)
        self.assertIsInstance(snapshot.tree, ET.Element)
        password = snapshot.root.find(id="org.example:id/password")
        self.assertIsNotNone(password)
        self.assertTrue(password.password)
        self.assertEqual("", password.text)
        self.assertEqual("", password.desc)
        self.assertEqual("Sign in to example",
                         snapshot.root.find(id="org.example:id/title").text)
        self.assertEqual("Sign in to example\nContinue\n", snapshot.describe())

    def test_the_json_example_is_the_system_dialog(self):
        json_text = fenced("json")
        data = json.loads(json_text)
        self.assertEqual(ENVELOPE_KEYS, set(data))
        self.assertEqual([1080, 2400], data["screen"])
        self.assertEqual("all", data["window"])
        self.assertEqual("com.android.systemui", data["package"])
        for node in walk_json(data["root"]):
            self.assertEqual(NODE_KEYS, set(node))
            self.assertEqual(4, len(node["bounds"]))

        snapshot = ui.Snapshot.from_payload(
            header(ui.FORMAT_JSON, ui.FLAG_SNAPSHOT),
            json_text.encode("utf-8"))
        self.assertEqual(42, snapshot.revision)
        self.assertEqual("all", snapshot.window)
        self.assertEqual("com.android.systemui", snapshot.package)
        self.assertEqual(
            "Allow Screen stream to start capturing?",
            snapshot.root.find(id="com.android.systemui:id/title").text)
        self.assertEqual("Start now",
                         snapshot.root.text_of(id="android:id/button1"))

    def test_the_text_and_event_examples(self):
        text_text = fenced("text")
        snapshot = ui.Snapshot.from_payload(
            header(ui.FORMAT_TEXT, ui.FLAG_SNAPSHOT, revision=41),
            text_text.encode("utf-8"))
        self.assertEqual("text", snapshot.format)
        self.assertEqual(("Sign in to example", "Continue"), snapshot.tree)
        self.assertEqual("Sign in to example\nContinue\n", snapshot.text)

        event_text = fenced("jsonl").strip()
        data = json.loads(event_text)
        self.assertEqual(EVENT_KEYS, set(data))
        event = ui.Event.from_payload(
            header(ui.FORMAT_EVENT_JSON, ui.FLAG_EVENT, type_code=32),
            event_text.encode("utf-8"))
        self.assertEqual("TYPE_WINDOW_STATE_CHANGED", event.type_name)
        self.assertEqual("com.android.systemui", event.package)
        self.assertEqual(
            "com.android.systemui.media.MediaProjectionPermissionActivity",
            event.cls)
        self.assertEqual(42, event.snapshot)
        self.assertEqual((), event.change_types)

    def test_the_gestures_contract_is_on_the_page(self):
        text = page()
        for instruction in ("`tap x y`", "`tap-id ID`", "`tap-text TEXT`",
                            "`swipe x1 y1 x2 y2 ms`", "`text VALUE`", "`back`",
                            "`home`", "`wait SELECTOR [ms]`", "`wait-gone",
                            "`wait-change", "`wait-quiet", "`expect SELECTOR`",
                            "`expect-gone SELECTOR`"):
            self.assertIn(instruction, text)
        for matcher in ("id=NAME", "text=VALUE", "contains=VALUE", "desc=VALUE",
                        "class=VALUE", "xml=FRAGMENT"):
            self.assertIn(matcher, text)
        flat = " ".join(text.split())
        self.assertIn("two strokes at once are one multi-touch gesture", flat)
        self.assertIn("gesture timeout after N ms", flat)
        self.assertIn("outside the snapshot's `screen` bounds", flat)
        self.assertIn("not dispatched again", flat)
        self.assertIn("actions.jsonl", text)
        self.assertIn("start_ns", text)
        self.assertIn("result=2", text)
        self.assertIn("canPerformGestures", text)

    def test_the_app_row_opens_the_system_consent_screen(self):
        for doc in (PAGE, APP_DOC):
            flat_doc = " ".join(doc.read_text(encoding="utf-8").split())
            with self.subTest(page=doc.name):
                self.assertIn(UI_ROW, flat_doc)
                self.assertIn("Settings.ACTION_ACCESSIBILITY_SETTINGS", flat_doc)
                self.assertIn("test phone only; see the docs", flat_doc)
        self.assertIn("cannot enable anything", " ".join(page().split()))

        activity = APP_ACTIVITY.read_text(encoding="utf-8")
        self.assertIn('"' + UI_ROW + '"', activity)
        self.assertIn("new Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)",
                      activity)
        self.assertIn("AccessibilityManager", activity)
        self.assertIn("getEnabledAccessibilityServiceList", activity)
        self.assertIn("UiService.class", activity)
        self.assertIn("onResume", activity)
        # The row reports the grant; the secure setting is neither read nor
        # written here, and there is no call that could enable the service.
        self.assertNotIn("Settings.Secure", activity)
        self.assertNotIn("putSecure", activity)
        self.assertNotIn("enabled_accessibility_services", activity)
        for fragment in ("no prompt", "whether or not a capture is running"):
            self.assertIn(fragment, activity)
            self.assertIn(fragment, " ".join(page().split()))

        manifest = APP_MANIFEST.read_text(encoding="utf-8")
        self.assertIn('android:name=".StreamUiActivity"', manifest)
        self.assertIn("android.intent.category.LAUNCHER", manifest)
        self.assertIn(
            'android:permission="android.permission.BIND_ACCESSIBILITY_SERVICE"',
            manifest)
        # The row adds no permission of its own.
        self.assertEqual(
            {"android.permission.INTERNET",
             "android.permission.FOREGROUND_SERVICE",
             "android.permission.FOREGROUND_SERVICE_MEDIA_PROJECTION"},
            set(re.findall(r'<uses-permission android:name="([^"]+)"', manifest)))

    def test_limits_page_has_no_stale_capture_or_file_claims(self):
        text = LIMITS_DOC.read_text(encoding="utf-8")
        flat = " ".join(text.split())
        for stale in ("fixed port 7100", "No audio, no file output",
                      "a recorder is a different tool"):
            with self.subTest(stale=stale):
                self.assertNotIn(stale, flat)
        self.assertIn("`start` and `status` report the ports actually bound", flat)
        self.assertIn("`record` and `recording` write an H.264 MP4", flat)
        self.assertIn("app.md#recording-to-a-file", text)
        # The accessibility half has its own contract, not this page's.
        self.assertIn("ui-stream.md", text)

    def test_the_links_resolve_and_the_pages_link_back(self):
        text = page()
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"^[a-z]+:", target) or target.startswith("#"):
                continue
            with self.subTest(link=target):
                self.assertTrue((PAGE.parent / target.split("#")[0]).exists(),
                                "%s does not resolve from docs/" % target)

        for name in ("app.md", "client.md", "library.md", "limits.md"):
            with self.subTest(page=name):
                self.assertIn("ui-stream.md",
                              (ROOT / "docs" / name).read_text(encoding="utf-8"))
        self.assertIn("docs/ui-stream.md",
                      (ROOT / "README.md").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
