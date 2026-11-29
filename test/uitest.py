"""In-memory builders for the UI stream tests: frames, snapshots and events.

No phone, no Android and no port of its own: these are the exact bytes the app
writes for one snapshot in each of the three formats and for one event. A test
serves them from a scripted socket, so a version bump, an unknown flag and a
truncated frame are deterministic.
"""

import json
import struct
import xml.etree.ElementTree as ET

MAGIC = b"SSUI"
VERSION = 1
HEADER = struct.Struct(">4sHHQQQIII")

FLAG_SNAPSHOT = 1
FLAG_EVENT = 2
FORMAT_XML = 0
FORMAT_JSON = 1
FORMAT_TEXT = 2
FORMAT_EVENT_JSON = 3

DEVICE_NS = 97123456789012
EVENT_MS = 97123456
REVISION = 41

# The node fields both the JSON and the XML rendering carry.
FLAGS = ("checkable", "checked", "clickable", "enabled", "focusable",
         "focused", "scrollable", "long-clickable", "password", "selected")


def frame(flags, payload, *, revision=REVISION, device_ns=DEVICE_NS,
          event_time_ms=EVENT_MS, format=FORMAT_JSON, type=0,
          version=VERSION, magic=MAGIC):
    """One UI frame, header and payload, exactly as the app writes it."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    return (HEADER.pack(magic, version, flags, device_ns, event_time_ms,
                        revision, format, type, len(payload)) + payload)


def tree():
    """A small tree: a title, a redacted password field, and a button."""
    return {
        "id": "",
        "class": "android.widget.FrameLayout",
        "package": "org.example",
        "text": "",
        "desc": "",
        "bounds": [0, 0, 1080, 2400],
        "password": False,
        "checkable": False,
        "checked": False,
        "clickable": False,
        "enabled": True,
        "focusable": False,
        "focused": False,
        "scrollable": False,
        "long_clickable": False,
        "selected": False,
        "editable": False,
        "children": [
            {
                "id": "org.example:id/title",
                "class": "android.widget.TextView",
                "package": "org.example",
                "text": "Hello & <world>",
                "desc": "",
                "bounds": [40, 100, 1040, 180],
                "password": False,
                "checkable": False,
                "checked": False,
                "clickable": False,
                "enabled": True,
                "focusable": False,
                "focused": False,
                "scrollable": False,
                "long_clickable": False,
                "selected": False,
                "editable": False,
                "children": [],
            },
            {
                # Android redacts this before either encoder sees it; the flag
                # stays, the text and description are empty in every format.
                "id": "org.example:id/password",
                "class": "android.widget.EditText",
                "package": "org.example",
                "text": "",
                "desc": "",
                "bounds": [40, 220, 1040, 300],
                "password": True,
                "checkable": False,
                "checked": False,
                "clickable": True,
                "enabled": True,
                "focusable": True,
                "focused": False,
                "scrollable": False,
                "long_clickable": False,
                "selected": False,
                "editable": True,
                "children": [],
            },
            {
                "id": "org.example:id/button",
                "class": "android.widget.Button",
                "package": "org.example",
                "text": "Continue",
                "desc": "Continue button",
                "bounds": [340, 340, 740, 420],
                "password": False,
                "checkable": False,
                "checked": False,
                "clickable": True,
                "enabled": True,
                "focusable": True,
                "focused": False,
                "scrollable": False,
                "long_clickable": False,
                "selected": False,
                "editable": False,
                "children": [],
            },
        ],
    }


def json_snapshot(revision=REVISION, device_ns=DEVICE_NS,
                  event_time_ms=EVENT_MS, root=None):
    return json.dumps({
        "v": 1,
        "device_ns": device_ns,
        "event_time_ms": event_time_ms,
        "revision": revision,
        "format": "json",
        "screen": [1080, 2400],
        "rotation": 0,
        "package": "org.example",
        "window": "app",
        "root": tree() if root is None else root,
    }, separators=(",", ":"))


def text_snapshot():
    """The text format: document-order visible labels, one per line."""
    return "Hello & <world>\nContinue\n"


def _xml_element(node, index):
    element = ET.Element("node", {
        "index": str(index),
        "text": node["text"],
        "resource-id": node["id"],
        "class": node["class"],
        "package": node["package"],
        "content-desc": node["desc"],
        "bounds": "[%d,%d][%d,%d]" % tuple(node["bounds"]),
    })
    for flag in FLAGS:
        key = flag
        element.set(flag, "true" if node.get(key, False) else "false")
    for child_index, child in enumerate(node["children"]):
        element.append(_xml_element(child, child_index))
    return element


def xml_snapshot(root=None):
    hierarchy = ET.Element("hierarchy", {"rotation": "0"})
    hierarchy.append(_xml_element(tree() if root is None else root, 0))
    return ("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
            + ET.tostring(hierarchy, encoding="unicode"))


def json_frame(revision=REVISION, **kwargs):
    return frame(FLAG_SNAPSHOT, json_snapshot(revision), revision=revision,
                 format=FORMAT_JSON, **kwargs)


def xml_frame(revision=REVISION, **kwargs):
    return frame(FLAG_SNAPSHOT, xml_snapshot(), revision=revision,
                 format=FORMAT_XML, **kwargs)


def text_frame(revision=REVISION, **kwargs):
    return frame(FLAG_SNAPSHOT, text_snapshot(), revision=revision,
                 format=FORMAT_TEXT, **kwargs)


def event_payload(revision=REVISION, snapshot=REVISION, n=42):
    return json.dumps({
        "v": 1,
        "n": n,
        "device_ns": DEVICE_NS + 88,
        "event_time_ms": EVENT_MS + 1,
        "type": 2048,
        "type_name": "TYPE_WINDOW_CONTENT_CHANGED",
        "package": "org.example",
        "class": "android.widget.FrameLayout",
        "content_change_types": ["CONTENT_CHANGE_TYPE_SUBTREE"],
        "window_id": 7,
        "snapshot": snapshot,
    }, separators=(",", ":"))


def event_frame(revision=REVISION, snapshot=REVISION, n=42):
    payload = event_payload(snapshot=snapshot, n=n)
    return frame(FLAG_EVENT, payload,
                 revision=0 if snapshot is None else revision, type=2048,
                 format=FORMAT_EVENT_JSON)
