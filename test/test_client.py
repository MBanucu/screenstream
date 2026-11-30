#!/usr/bin/env python3
"""Offline checks for the raw frame protocol; no phone and no socket.

Frames are built in memory and served by a socket-like object, so the cases a
real TCP connection produces by accident - a frame split across reads, two
frames in one read, a header that stops halfway - are deterministic here.
"""

import importlib.util
import os
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "client"))
sys.path.insert(0, str(HERE))

import screenstream_client as client  # noqa: E402
import screenstream_client.cli as cli  # noqa: E402
import streamtest  # noqa: E402


def connection(data, reads=None, eof=True):
    return client.Connection(streamtest.FakeSocket(data, reads, eof=eof))


class FrameParsingTests(unittest.TestCase):
    def test_frame_split_across_reads(self):
        data = streamtest.frame_bytes(7, 123456789, width=3, height=2)
        link = connection(data, reads=[1] * len(data))
        frame = link.read_frame()
        self.assertEqual(7, frame.number)
        self.assertEqual(123456789, frame.timestamp_ns)
        self.assertEqual(3 * 4 * 2, frame.size)
        self.assertEqual(data[-frame.size:], frame.pixels)
        self.assertEqual((2, 0), frame.protocol_version)

    def test_two_frames_in_one_read(self):
        data = (streamtest.frame_bytes(1, 100, width=2, height=1)
                + streamtest.frame_bytes(2, 200, width=2, height=1))
        # The fake serves everything the caller asks for from one byte string:
        # both frames are available together, as one TCP read can deliver them.
        link = connection(data, reads=[len(data)])
        first = link.read_frame()
        second = link.read_frame()
        self.assertEqual((1, 100), (first.number, first.timestamp_ns))
        self.assertEqual((2, 200), (second.number, second.timestamp_ns))
        with self.assertRaises(client.ConnectionClosed):
            link.read_frame()

    def test_zero_length_header_is_a_sentence_not_a_decode_error(self):
        with self.assertRaises(client.ConnectionClosed) as caught:
            connection(b"").read_frame()
        self.assertIn("closed", str(caught.exception))
        self.assertIn("frame header", str(caught.exception))
        self.assertNotIsInstance(caught.exception, struct.error)

    def test_partial_header_is_a_sentence_not_a_decode_error(self):
        data = streamtest.frame_bytes(1, 1)[:10]
        with self.assertRaises(client.ConnectionClosed) as caught:
            connection(data).read_frame()
        self.assertIn("frame header", str(caught.exception))
        self.assertIn("bytes", str(caught.exception))
        self.assertNotIsInstance(caught.exception, struct.error)

    def test_a_newer_minor_is_accepted(self):
        data = streamtest.frame_bytes(1, 1, minor=9)
        frame = connection(data).read_frame()
        self.assertEqual((2, 9), frame.protocol_version)

    def test_partial_header_timeout_is_a_sentence_too(self):
        data = streamtest.frame_bytes(1, 1)[:10]
        with self.assertRaises(client.ProtocolError) as caught:
            connection(data, eof=False).read_frame(0.01)
        self.assertIn("stopped in the middle", str(caught.exception))

    def test_unknown_major_version_is_refused_with_a_sentence(self):
        data = streamtest.frame_bytes(1, 1, major=3, minor=4)
        with self.assertRaises(client.ProtocolError) as caught:
            connection(data).read_frame()
        message = str(caught.exception)
        self.assertIn("protocol 3.4", message)
        self.assertIn("understands 2.x", message)
        self.assertIn("upgrade", message)
        self.assertNotIsInstance(caught.exception, struct.error)

    def test_unknown_magic_is_not_read_as_fields(self):
        with self.assertRaises(client.ProtocolError) as caught:
            connection(b"HTTP/1.1 200 OK\r\n").read_frame()
        self.assertIn("not a frame header", str(caught.exception))

    def test_legacy_raw1_frame_is_still_accepted(self):
        data = streamtest.legacy_frame_bytes(5, 500, width=2, height=2)
        frame = connection(data).read_frame()
        self.assertEqual(5, frame.number)
        self.assertEqual((1, 0), frame.protocol_version)
        self.assertEqual(2 * 4 * 2, frame.size)

    def test_impossible_geometry_is_refused(self):
        # stride smaller than one RGBA row cannot describe a frame.
        data = streamtest.frame_bytes(1, 1, width=8, height=1, stride=4)
        with self.assertRaises(client.ProtocolError) as caught:
            connection(data).read_frame()
        self.assertIn("impossible frame geometry", str(caught.exception))

    def test_frame_is_the_documented_four_tuple_first(self):
        frame = connection(streamtest.frame_bytes(3, 30)).read_frame()
        number, timestamp_ns, size, pixels = frame
        self.assertEqual(3, number)
        self.assertEqual(30, timestamp_ns)
        self.assertEqual(frame.size, size)
        self.assertEqual(frame.pixels, pixels)

    def test_padded_rows_are_removed_for_a_picture(self):
        # 2x2, stride 12: each row is two RGBA pixels (8 bytes) and 4 of padding.
        pixels = (b"a1b2c3d4" + b"PPPP" + b"e5f6g7h8" + b"QQQQ")
        data = streamtest.frame_bytes(1, 1, width=2, height=2, stride=12,
                                      pixels=pixels)
        frame = connection(data).read_frame()
        self.assertEqual(b"a1b2c3d4e5f6g7h8", frame.body)

    def test_frames_iterator_stops_at_the_close(self):
        data = (streamtest.frame_bytes(1, 1) + streamtest.frame_bytes(2, 2))
        self.assertEqual([1, 2], [f.number for f in connection(data).frames()])

    def test_module_level_helpers_take_a_connection(self):
        data = streamtest.frame_bytes(4, 40)
        link = connection(data)
        self.assertEqual(4, client.wait_for_change(link, 1.0).number)
        self.assertEqual([], list(client.frames(link)))


class WaitForChangeTests(unittest.TestCase):
    def test_returns_the_next_frame_after_since(self):
        data = (streamtest.frame_bytes(1, 10) + streamtest.frame_bytes(2, 20))
        link = connection(data)
        first = link.wait_for_change(1.0)
        second = link.wait_for_change(1.0, since=first.number)
        self.assertEqual(1, first.number)
        self.assertEqual(2, second.number)

    def test_a_still_screen_times_out_with_none(self):
        link = connection(b"", eof=False)
        started = time.monotonic()
        self.assertIsNone(link.wait_for_change(0.05))
        self.assertLess(time.monotonic() - started, 2.0)


class VersionTests(unittest.TestCase):
    """One version for the AAR and the client, and one protocol major."""

    def test_pyproject_gradle_and_build_sh_agree(self):
        pyproject = (ROOT / "client" / "pyproject.toml").read_text()
        match = re.search(r'(?m)^version = "([^"]+)"', pyproject)
        self.assertIsNotNone(match, "no version in client/pyproject.toml")
        pyproject_version = match.group(1)

        # The version catalog is the build's single source; the helper is what
        # build.sh and publish.sh use, so this checks the real path rather than a
        # copied literal.
        catalog_version = subprocess.check_output(
            [sys.executable, str(ROOT / "tools" / "versions.py"), "projectVersion"],
            text=True).strip()
        self.assertEqual(pyproject_version, catalog_version)

        gradle = (ROOT / "build.gradle.kts").read_text()
        self.assertIn("libs.versions.projectVersion.get()", gradle)
        self.assertNotRegex(gradle, r'getOrElse\("0\.\d+\.\d+"\)')
        script = (ROOT / "build.sh").read_text()
        self.assertIn('toml_value projectVersion', script)

    def test_the_client_speaks_the_javas_header_version(self):
        java = (ROOT / "src/main/java/io/github/mbanucu/screenstream/"
                "ScreenStream.java").read_text()
        major = int(re.search(r"PROTOCOL_MAJOR = (\d+);", java).group(1))
        minor = int(re.search(r"PROTOCOL_MINOR = (\d+);", java).group(1))
        self.assertEqual(client.PROTOCOL_MAJOR, major)
        self.assertEqual(client.PROTOCOL_MINOR, minor)
        self.assertIn('put((byte) \'R\').put((byte) \'A\')'
                      '.put((byte) \'W\').put((byte) \'2\')', java.replace("\n", ""))
        # The state file carries the same version on both the live and idle path.
        self.assertEqual(2, java.count('out.append("protocol=")'))

    def test_header_is_the_documented_size(self):
        self.assertEqual(40, client.HEADER.size)
        self.assertEqual(36, client.LEGACY_HEADER.size)


class PackagingTests(unittest.TestCase):
    """The archives are what a user receives: both must carry the GPL text.

    ``build`` is not a runtime dependency of the client, so this skips with a
    reason on a machine that has not installed it; CI installs it before the
    host-side tests so the assertion actually runs there.
    """

    @classmethod
    def setUpClass(cls):
        missing = [name for name in ("build", "setuptools")
                   if importlib.util.find_spec(name) is None]
        if missing:
            raise unittest.SkipTest(
                "the packaging test needs " + " and ".join(missing)
                + " (python3 -m pip install build setuptools)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-client-dist-")
        base = Path(cls.tmp.name)
        # Build a copy: setuptools leaves build/ and *.egg-info beside the
        # project, and a test should not dirty the checkout it runs in.
        source = base / "client"
        shutil.copytree(ROOT / "client", source,
                        ignore=shutil.ignore_patterns("build", "dist",
                                                      "*.egg-info", "__pycache__"))
        cls.dist = base / "dist"
        built = subprocess.run(
            [sys.executable, "-m", "build", "--no-isolation",
             "--outdir", str(cls.dist), str(source)],
            capture_output=True, text=True)
        if built.returncode != 0:
            raise AssertionError("python3 -m build failed:\n"
                                 + built.stdout + built.stderr)
        cls.wheels = sorted(cls.dist.glob("*.whl"))
        cls.sdists = sorted(cls.dist.glob("*.tar.gz"))
        cls.licence = (ROOT / "LICENSE").read_bytes()

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def test_client_licence_is_the_repository_licence(self):
        # A copy, not a symlink or a path outside the project: PEP 639 forbids
        # the latter, and a copy that drifts is worse than no copy.
        shipped = (ROOT / "client" / "LICENSE").read_bytes()
        self.assertEqual(self.licence, shipped,
                         "client/LICENSE must be a byte copy of the repository LICENSE")

    def test_the_wheel_carries_the_licence(self):
        self.assertEqual(1, len(self.wheels),
                         "expected one wheel, found " + repr(self.wheels))
        with zipfile.ZipFile(self.wheels[0]) as wheel:
            names = wheel.namelist()
            licences = [name for name in names
                        if name.endswith("/licenses/LICENSE")]
            self.assertEqual(1, len(licences),
                             "the wheel has no .dist-info/licenses/LICENSE:\n"
                             + "\n".join(names))
            self.assertEqual(self.licence, wheel.read(licences[0]))
            metadata = wheel.read(
                next(name for name in names
                     if name.endswith(".dist-info/METADATA"))).decode("utf-8")
        self.assertIn("License-Expression: GPL-3.0-or-later", metadata)
        self.assertIn("License-File: LICENSE", metadata)

    def test_the_sdist_carries_the_licence(self):
        self.assertEqual(1, len(self.sdists),
                         "expected one sdist, found " + repr(self.sdists))
        with tarfile.open(self.sdists[0]) as sdist:
            names = sdist.getnames()
            licences = [name for name in names if name.endswith("/LICENSE")]
            self.assertEqual(1, len(licences),
                             "the sdist has no LICENSE:\n" + "\n".join(names))
            self.assertEqual(self.licence, sdist.extractfile(licences[0]).read())
            info_name = next(name for name in names
                             if name.endswith("/PKG-INFO"))
            metadata = sdist.extractfile(info_name).read().decode("utf-8")
        self.assertIn("License-Expression: GPL-3.0-or-later", metadata)
        self.assertIn("License-File: LICENSE", metadata)


class SavePngTests(unittest.TestCase):
    """A frame is raw RGBA bytes, so the ffmpeg pipe is binary, never text."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="screenstream-png-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.frame = client.Frame(
            number=3,
            timestamp_ns=123_000_000_000,
            size=16,
            pixels=bytes(range(16)),
            width=2,
            height=2,
            stride=8,
            pixel_format=1,
            protocol_version=(2, 0),
        )

    def fake_ffmpeg(self):
        """A stand-in that consumes stdin and writes the output path."""
        directory = self.root / "bin"
        directory.mkdir()
        script = directory / "ffmpeg"
        script.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            "data = sys.stdin.buffer.read()\n"
            "open(os.environ['FAKE_FFMPEG_IN'], 'wb').write(data)\n"
            "open(os.environ['FAKE_FFMPEG_ARGV'], 'w').write("
            "'\\n'.join(sys.argv))\n"
            "open(sys.argv[-1], 'wb').write(b'\\x89PNG\\r\\n\\x1a\\n')\n",
            encoding="utf-8")
        script.chmod(0o755)
        seen = self.root / "stdin.bin"
        argv = self.root / "argv.txt"
        return directory, seen, argv

    def test_bytes_reach_ffmpeg_without_a_text_encode(self):
        directory, seen, argv = self.fake_ffmpeg()
        out = self.root / "frame.png"
        with mock.patch.dict(os.environ, {
                "PATH": "%s%s%s" % (directory, os.pathsep, os.environ["PATH"]),
                "FAKE_FFMPEG_IN": str(seen),
                "FAKE_FFMPEG_ARGV": str(argv)}):
            client.save_png(self.frame, out)
        self.assertEqual(self.frame.body, seen.read_bytes())
        recorded = argv.read_text(encoding="utf-8")
        self.assertIn("-video_size\n2x2", recorded)
        self.assertIn(str(out), recorded)
        self.assertEqual(b"\x89PNG\r\n\x1a\n", out.read_bytes())

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is not installed")
    def test_a_real_ffmpeg_decodes_the_frame(self):
        out = self.root / "real.png"
        client.save_png(self.frame, out)
        data = out.read_bytes()
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertGreater(len(data), 50)

    def test_the_cli_writes_the_frames_it_receives(self):
        directory, _, _ = self.fake_ffmpeg()
        out = self.root / "frames"
        data = streamtest.frame_bytes(1, 5_000_000_000, width=2, height=2)

        def attached(host, port, timeout=10.0):
            return client.Connection(streamtest.FakeSocket(data))

        with mock.patch.object(cli, "connect", attached), \
                mock.patch.dict(os.environ, {
                    "PATH": "%s%s%s" % (directory, os.pathsep,
                                        os.environ["PATH"]),
                    "FAKE_FFMPEG_IN": str(self.root / "stdin.bin"),
                    "FAKE_FFMPEG_ARGV": str(self.root / "argv.txt")}):
            code = cli.stream_main(
                ["--frames-dir", str(out), "--frames", "1", "--quiet"])
        self.assertEqual(0, code)
        written = list(out.glob("*.png"))
        self.assertEqual(1, len(written))
        self.assertIn("frame-00001-5000000000.png", written[0].name)


if __name__ == "__main__":
    unittest.main()
