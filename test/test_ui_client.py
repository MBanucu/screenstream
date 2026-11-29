#!/usr/bin/env python3
"""Offline checks for the Python UI client; no phone and no Android.

A scripted loopback server speaks fixed frames: one snapshot in each of the
three formats, an event, a version bump, a message with a flag bit a newer
server may use, a truncated frame, and a reconnect that repeats a revision.
The tests assert the parser, the ``UiNode`` tree, the event fields, and that a
reconnected stream never yields a revision at or below one it already yielded.
"""

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(HERE))

import screenstream_client.ui as ui  # noqa: E402
import uitest  # noqa: E402
from screenstream_client.cli import ui_main  # noqa: E402

LIVE = os.environ.get("SCREENSTREAM_UI") == "1"


class ScriptedServer:
    """A loopback server that sends one scripted byte string per connection."""

    def __init__(self, scripts):
        self.scripts = [bytes(script) for script in scripts]
        self.accepted = 0
        self.error = None
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            for script in self.scripts:
                connection, _ = self.sock.accept()
                self.accepted += 1
                try:
                    connection.settimeout(2)
                    connection.sendall(script)
                    try:
                        connection.shutdown(socket.SHUT_WR)
                    except OSError:
                        pass
                finally:
                    connection.close()
        except socket.timeout:
            pass
        except OSError as failed:
            self.error = failed
        finally:
            try:
                self.sock.close()
            except OSError:
                pass

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass
        self.thread.join(2)


class UiClientCase(unittest.TestCase):
    def serve(self, scripts):
        server = ScriptedServer(scripts)
        self.addCleanup(server.close)
        return server

    def stream(self, server, format="json", **kwargs):
        options = {"connect_timeout": 2.0, "read_timeout": 0.2,
                   "reconnect_delay": 0.01}
        options.update(kwargs)
        stream = ui.UiStream("127.0.0.1", server.port, format, **options)
        self.addCleanup(stream.close)
        return stream


class SnapshotParsingTests(UiClientCase):
    def test_the_stream_is_an_iterator_too(self):
        server = self.serve([uitest.json_frame(41)])
        stream = self.stream(server)
        with stream:
            self.assertEqual(41, next(stream).revision)

    def test_json_snapshot_is_a_tree_of_nodes(self):
        server = self.serve([uitest.json_frame(41)])
        with self.stream(server) as stream:
            snapshot = stream.read(2)

        self.assertIsInstance(snapshot, ui.Snapshot)
        self.assertEqual(41, snapshot.revision)
        self.assertEqual(uitest.DEVICE_NS, snapshot.device_ns)
        self.assertEqual(uitest.EVENT_MS, snapshot.event_time_ms)
        self.assertEqual("json", snapshot.format)
        self.assertEqual((1080, 2400), snapshot.screen)
        self.assertEqual("org.example", snapshot.package)
        self.assertEqual("app", snapshot.window)
        self.assertEqual(snapshot.root, snapshot.tree)
        self.assertEqual(3, len(snapshot.root.children))

    def test_find_text_of_and_describe_read_like_a_test(self):
        server = self.serve([uitest.json_frame(41)])
        with self.stream(server) as stream:
            root = stream.read(2).root

        title = root.find(id="org.example:id/title")
        self.assertIsNotNone(title)
        self.assertEqual("android.widget.TextView", title.cls)
        self.assertEqual("Hello & <world>", title.text)
        self.assertEqual((40, 100, 1040, 180), title.bounds)
        self.assertEqual("Continue", root.text_of(text="Continue"))
        self.assertEqual("Continue",
                         root.text_of(cls="android.widget.Button"))
        self.assertEqual("Continue button",
                         root.find(cls="android.widget.Button").desc)
        self.assertEqual("missing", root.text_of(id="no/such/id",
                                                 default="missing"))
        self.assertEqual("Hello & <world>",
                         root.find(text="Hello", contains=True).text)
        self.assertEqual(1, len(root.find_all(cls="android.widget.Button")))
        self.assertEqual(uitest.text_snapshot(), root.describe())
        self.assertEqual("Continue\n", root.find(
            id="org.example:id/button").describe())

    def test_a_password_node_is_empty_and_still_flagged(self):
        server = self.serve([uitest.json_frame(41)])
        with self.stream(server) as stream:
            root = stream.read(2).root
        password = root.find(id="org.example:id/password")
        self.assertTrue(password.password)
        self.assertEqual("", password.text)
        self.assertEqual("", password.desc)
        self.assertNotIn("password", root.describe())

    def test_xml_is_text_plus_an_element_tree_and_the_same_nodes(self):
        xml_server = self.serve([uitest.xml_frame(41)])
        json_server = self.serve([uitest.json_frame(41)])
        with self.stream(xml_server, format="xml") as stream:
            xml_snapshot = stream.read(2)
        with self.stream(json_server, format="json") as stream:
            json_snapshot = stream.read(2)

        self.assertEqual("xml", xml_snapshot.format)
        self.assertIsInstance(xml_snapshot.tree, ET.Element)
        self.assertEqual("hierarchy", xml_snapshot.tree.tag)
        self.assertIs(xml_snapshot.xml_root, xml_snapshot.tree)
        self.assertTrue(xml_snapshot.text.startswith("<?xml"))
        self.assertEqual("Hello & <world>",
                         xml_snapshot.root.find(
                             id="org.example:id/title").text)
        self.assertTrue(xml_snapshot.root.find(
            id="org.example:id/password").password)
        self.assertEqual("", xml_snapshot.root.find(
            id="org.example:id/password").text)
        self.assertEqual(uitest.text_snapshot(), xml_snapshot.describe())
        self.assertEqual(json_snapshot.root.describe(), xml_snapshot.describe())

        json_nodes = list(_walk(json_snapshot.root))
        xml_nodes = list(_walk(xml_snapshot.root))
        self.assertEqual(len(json_nodes), len(xml_nodes))
        for json_node, xml_node in zip(json_nodes, xml_nodes):
            self.assertEqual(json_node.id, xml_node.id)
            self.assertEqual(json_node.cls, xml_node.cls)
            self.assertEqual(json_node.pkg, xml_node.pkg)
            self.assertEqual(json_node.text, xml_node.text)
            self.assertEqual(json_node.desc, xml_node.desc)
            self.assertEqual(json_node.bounds, xml_node.bounds)
            self.assertEqual(json_node.password, xml_node.password)

    def test_text_snapshot_keeps_lines_and_renders_them(self):
        server = self.serve([uitest.text_frame(41)])
        with self.stream(server, format="text") as stream:
            snapshot = stream.read(2)

        self.assertEqual("text", snapshot.format)
        self.assertIsNone(snapshot.root)
        self.assertEqual(("Hello & <world>", "Continue"), snapshot.tree)
        self.assertEqual(["Hello & <world>", "Continue"], snapshot.lines)
        self.assertEqual(uitest.text_snapshot(), snapshot.describe())
        self.assertEqual(uitest.text_snapshot(), snapshot.text)

    def test_a_snapshot_in_another_format_is_skipped(self):
        # The server may send every configured rendering of one revision; a
        # client that asked for json ignores the xml and text copies.
        server = self.serve([uitest.xml_frame(41) + uitest.json_frame(41)
                             + uitest.text_frame(41) + uitest.json_frame(42)])
        stream = self.stream(server)
        with stream:
            first = stream.read(2)
            second = stream.read(2)
        self.assertEqual(41, first.revision)
        self.assertEqual(42, second.revision)
        self.assertEqual("json", first.format)
        self.assertEqual(2, stream.skipped)


class EventParsingTests(UiClientCase):
    def test_an_event_carries_the_ndjson_fields(self):
        server = self.serve([uitest.event_frame(41, snapshot=41, n=42)])
        with self.stream(server) as stream:
            event = stream.read(2)

        self.assertIsInstance(event, ui.Event)
        self.assertEqual(42, event.n)
        self.assertEqual(2048, event.type)
        self.assertEqual("TYPE_WINDOW_CONTENT_CHANGED", event.type_name)
        self.assertEqual("org.example", event.package)
        self.assertEqual("android.widget.FrameLayout", event.cls)
        self.assertEqual(("CONTENT_CHANGE_TYPE_SUBTREE",), event.change_types)
        self.assertEqual(event.change_types, event.content_change_types)
        self.assertEqual(7, event.window_id)
        self.assertEqual(41, event.snapshot)
        self.assertEqual(41, event.revision)
        self.assertEqual(uitest.DEVICE_NS + 88, event.device_ns)
        self.assertEqual(uitest.EVENT_MS + 1, event.event_time_ms)
        self.assertEqual(uitest.event_payload(snapshot=41).encode(),
                         event.raw)

    def test_a_coalesced_event_has_a_null_snapshot(self):
        server = self.serve([uitest.event_frame(0, snapshot=None)])
        with self.stream(server) as stream:
            event = stream.read(2)
        self.assertIsNone(event.snapshot)
        self.assertEqual(0, event.revision)


class CompatibilityTests(UiClientCase):
    def test_an_unknown_major_version_is_refused_with_a_sentence(self):
        server = self.serve([uitest.frame(
            uitest.FLAG_SNAPSHOT, uitest.json_snapshot(), version=2)])
        stream = self.stream(server)
        with stream:
            with self.assertRaises(ui.UiProtocolError) as caught:
                stream.read(2)
        message = str(caught.exception)
        self.assertIn("version 2", message)
        self.assertIn("version 1", message)
        self.assertIn("upgrade", message)
        self.assertEqual(0, stream.reconnects)
        time.sleep(0.05)
        self.assertEqual(1, server.accepted)

    def test_an_unknown_magic_is_not_read_as_fields(self):
        server = self.serve([uitest.frame(
            uitest.FLAG_SNAPSHOT, uitest.json_snapshot(), magic=b"NOPE")])
        with self.stream(server) as stream:
            with self.assertRaises(ui.UiProtocolError) as caught:
                stream.read(2)
        self.assertIn("not a UI frame", str(caught.exception))

    def test_a_message_with_an_unknown_flag_bit_is_skipped(self):
        future = uitest.frame(uitest.FLAG_SNAPSHOT | 4,
                              uitest.json_snapshot(41))
        server = self.serve([future + uitest.json_frame(42)])
        stream = self.stream(server)
        with stream:
            snapshot = stream.read(2)
        self.assertEqual(42, snapshot.revision)
        self.assertEqual(1, stream.skipped)

    def test_a_truncated_frame_raises_its_own_error(self):
        server = self.serve([uitest.json_frame(41)[:60]])
        stream = self.stream(server, reconnect=False)
        with stream:
            with self.assertRaises(ui.TruncatedFrame) as caught:
                stream.read(2)
        self.assertIn("truncated UI frame", str(caught.exception))
        self.assertIsInstance(caught.exception, ui.UiConnectionClosed)


class ReconnectTests(UiClientCase):
    def test_a_truncated_frame_is_a_drop_the_loop_reconnects_from(self):
        server = self.serve([uitest.json_frame(41)[:60],
                             uitest.json_frame(50)])
        stream = self.stream(server)
        with stream:
            snapshot = stream.read(2)
        self.assertEqual(50, snapshot.revision)
        self.assertGreaterEqual(stream.reconnects, 1)
        self.assertEqual(2, server.accepted)

    def test_a_reconnect_never_yields_a_repeated_revision(self):
        server = self.serve([uitest.json_frame(10),
                             uitest.json_frame(10) + uitest.json_frame(11)])
        stream = self.stream(server)
        revisions = []
        with stream:
            for _ in range(2):
                message = stream.read(2)
                revisions.append(message.revision)
        self.assertEqual([10, 11], revisions)
        self.assertGreaterEqual(stream.reconnects, 1)
        self.assertGreaterEqual(stream.skipped, 1)

    def test_an_iterator_ends_on_a_clean_close_when_not_reconnecting(self):
        server = self.serve([uitest.json_frame(5)])
        stream = self.stream(server, reconnect=False)
        with stream:
            seen = [message.revision for message in stream
                    if isinstance(message, ui.Snapshot)]
        self.assertEqual([5], seen)


class CommandLineTests(UiClientCase):
    def run_ui(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ui_main(args)
        return code, out.getvalue(), err.getvalue()

    def test_count_one_prints_one_snapshot(self):
        server = self.serve([uitest.json_frame(41)])
        code, out, err = self.run_ui(["--host", "127.0.0.1", "--port",
                                      str(server.port), "--count", "1",
                                      "--timeout", "2"])
        self.assertEqual(0, code, err)
        self.assertEqual(uitest.json_snapshot() + "\n", out)

    def test_a_refused_port_exits_non_zero_with_a_sentence(self):
        # Bound but not listening: connect is refused immediately, and the
        # short timeout keeps the retry loop from hiding it.
        holder = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.addCleanup(holder.close)
        holder.bind(("127.0.0.1", 0))
        port = holder.getsockname()[1]
        code, _, err = self.run_ui(["--host", "127.0.0.1", "--port", str(port),
                                    "--count", "1", "--timeout", "0.3"])
        self.assertEqual(1, code)
        self.assertIn("cannot reach the UI stream", err)
        self.assertIn(str(port), err)

    def test_out_writes_the_recorder_layout(self):
        server = self.serve([uitest.json_frame(41)
                             + uitest.event_frame(41, snapshot=41, n=1)
                             + uitest.json_frame(42)])
        with tempfile.TemporaryDirectory(prefix="screenstream-ui-cli-") as tmp:
            code, _, err = self.run_ui([
                "--host", "127.0.0.1", "--port", str(server.port),
                "--count", "2", "--out", tmp, "--timeout", "2"])
            self.assertEqual(0, code, err)

            rows = Path(tmp, "index.csv").read_text().splitlines()
            self.assertEqual("n,device_ns,wall_ms,revision,trigger,bytes,format",
                             rows[0])
            self.assertEqual(2, len(rows) - 1)
            first = rows[1].split(",")
            second = rows[2].split(",")
            self.assertEqual(("1", "41", "start", "json"),
                             (first[0], first[3], first[4], first[6]))
            self.assertEqual(("2", "42", "change", "json"),
                             (second[0], second[3], second[4], second[6]))
            self.assertEqual(len(uitest.json_snapshot(41)),
                             int(first[5]))

            self.assertEqual(uitest.json_snapshot(41).encode(),
                             Path(tmp, "ui-00001.json").read_bytes())
            self.assertEqual(uitest.json_snapshot(42).encode(),
                             Path(tmp, "ui-00002.json").read_bytes())
            self.assertEqual(uitest.json_snapshot(42).encode(),
                             Path(tmp, "latest.json").read_bytes())
            self.assertFalse(Path(tmp, "ui-00003.json").exists())

            events = Path(tmp, "events.ndjson").read_text().splitlines()
            self.assertEqual(1, len(events))
            self.assertEqual(uitest.event_payload(snapshot=41, n=1), events[0])
            self.assertEqual(json.loads(uitest.event_payload(snapshot=41, n=1)),
                             json.loads(events[0]))
            self.assertEqual(41, json.loads(events[0])["snapshot"])

    def test_follow_prints_one_line_per_event_with_its_revision(self):
        server = self.serve([uitest.json_frame(41)
                             + uitest.event_frame(41, snapshot=41, n=1)])
        code, out, err = self.run_ui([
            "--host", "127.0.0.1", "--port", str(server.port),
            "--follow", "--timeout", "0.3"])
        self.assertEqual(0, code, err)
        self.assertIn("snapshot revision=41", out)
        self.assertIn("event n=1 type=TYPE_WINDOW_CONTENT_CHANGED "
                      "revision=41", out)

    def test_the_console_script_is_declared(self):
        pyproject = (ROOT / "client" / "pyproject.toml").read_text()
        self.assertIn(
            'screenstream-ui = "screenstream_client.cli:ui_main"', pyproject)

    def test_the_cli_help_lists_the_ui_flags(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as caught:
                ui_main(["--help"])
        self.assertEqual(0, caught.exception.code)
        for flag in ("--format", "--count", "--follow", "--out", "--timeout"):
            self.assertIn(flag, out.getvalue())


def _walk(node):
    yield node
    for child in node.children:
        yield from _walk(child)


@unittest.skipUnless(
    LIVE,
    "live UI test: set SCREENSTREAM_UI=1 with the app running and "
    "accessibility enabled; the emulator CI cannot enable the service")
class LiveUiTests(unittest.TestCase):
    """One snapshot from a real service; documented with the recipe in
    docs/client.md. Enabling accessibility is a person's act, so CI skips."""

    def test_one_snapshot_has_a_clock_and_a_tree(self):
        host = os.environ.get("SCREENSTREAM_UI_HOST", "127.0.0.1")
        port = int(os.environ.get("SCREENSTREAM_UI_PORT", "7102"))
        try:
            with ui.UiStream(host, port, "json", connect_timeout=10) as stream:
                snapshot = next((message for message in stream.messages(10)
                                 if isinstance(message, ui.Snapshot)), None)
        except ui.UiConnectionError as failed:
            self.skipTest("UI stream not running (enable accessibility on the "
                          "device, then ui_start): %s" % failed)
        if snapshot is None:
            self.skipTest("no snapshot arrived; is accessibility enabled and "
                          "the UI stream started?")
        self.assertGreater(snapshot.revision, 0)
        self.assertGreater(snapshot.device_ns, 0)
        self.assertGreaterEqual(snapshot.screen[0], 0)
        self.assertIsNotNone(snapshot.root)


if __name__ == "__main__":
    unittest.main()
