#!/usr/bin/env python3
"""Host-side checks for the run helper: no phone, no emulator, no real MP4.

A fake ``adb`` (``test/fakeadb.py``) answers the commands the helper sends and
keeps its state in a temporary directory. The tests therefore exercise the
commands, the replies and the artifact layout as a caller sees them; the only
thing not exercised is the phone. ``test_a_mark_extracts_its_frame`` uses a
real MP4 made by ffmpeg when it is installed, and skips otherwise; the helper
never grows an encoder of its own.
"""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "client"))

from screenstream_client.run import (  # noqa: E402
    Action,
    DeviceError,
    FrameError,
    GestureError,
    Mark,
    PinError,
    Run,
    RunError,
    RunStateError,
)

FAKE = HERE / "fakeadb.py"
BASE_NS = 1_000_000_000_000

RUN_KEYS = {
    "source", "contract", "version", "replaced_version", "apk", "apk_sha256",
    "package", "serial", "started", "stopped", "state", "record", "ui_record",
    "recording_from_ns", "recording_from_ns_initial", "duration_ms", "marks",
    "gestures", "snapshots", "artifacts", "restore", "errors",
}


class RunTests(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="screenstream-run-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.state.mkdir()
        self.apk = self.root / "screenstream-app.apk"
        self.apk.write_bytes(b"the pinned APK file")
        self.digest = hashlib.sha256(self.apk.read_bytes()).hexdigest()
        patch = mock.patch.dict(os.environ, {
            "FAKE_ADB_STATE": str(self.state),
        })
        patch.start()
        self.addCleanup(patch.stop)
        self.out = self.root / "run"
        self._init = {}

    def init(self, **values):
        self._init.update(values)
        os.environ["FAKE_ADB_INIT"] = json.dumps(self._init)

    def make_run(self, **overrides):
        options = dict(
            out=self.out,
            serial="emulator-5554",
            apk=self.apk,
            version="0.4.0",
            sha256=self.digest,
            adb=[sys.executable, str(FAKE)],
            timeout=2.0,
            poll=0.01,
        )
        options.update(overrides)
        return Run(**options)

    def calls(self):
        path = self.state / "calls.log"
        if not path.is_file():
            return []
        return [line for line in path.read_text(encoding="utf-8").splitlines()
                if line]

    def document(self):
        return json.loads((self.out / "run.json").read_text(encoding="utf-8"))

    def fake_state(self):
        return json.loads((self.state / "state.json").read_text(
            encoding="utf-8"))

    def test_start_records_stops_and_writes_the_documented_run(self):
        with self.make_run() as run:
            run.start()
            mark = run.mark("install-done")
            run.sequence("tap-text Continue", "wait-change 5000")
            run.tap_text("Sign in")
            snapshot = run.snapshot()
            run.stop()

        self.assertIsInstance(mark, Mark)
        self.assertTrue(snapshot.is_file())
        document = self.document()
        self.assertEqual(RUN_KEYS, set(document))
        self.assertEqual("screenstream", document["source"])
        self.assertEqual("0.4.0", document["version"])
        self.assertEqual(self.digest, document["apk_sha256"])
        self.assertEqual("emulator-5554", document["serial"])
        self.assertEqual("stopped", document["state"])
        self.assertTrue(document["started"].endswith("Z"))
        self.assertTrue(document["stopped"].endswith("Z"))
        self.assertEqual(BASE_NS, document["recording_from_ns"])
        self.assertEqual(BASE_NS, document["recording_from_ns_initial"])
        self.assertEqual(2000, document["duration_ms"])
        self.assertEqual("screen.mp4", document["artifacts"]["mp4"])
        self.assertEqual("screen.frames.csv", document["artifacts"]["timeline"])
        self.assertEqual("index.csv", document["artifacts"]["ui"]["index"])
        self.assertEqual("events.ndjson", document["artifacts"]["ui"]["events"])
        self.assertEqual("actions.jsonl", document["artifacts"]["ui"]["actions"])
        self.assertEqual(["snapshot-01.json"],
                         document["artifacts"]["snapshots"])
        self.assertEqual(2, len(document["gestures"]))
        self.assertEqual("ui_sequence", document["gestures"][0]["method"])
        self.assertEqual(0, document["gestures"][0]["result"])
        self.assertTrue((self.out / "screen.mp4").is_file())
        self.assertTrue((self.out / "screen.frames.csv").is_file())
        self.assertTrue((self.out / "index.csv").is_file())
        self.assertTrue((self.out / "actions.jsonl").is_file())
        self.assertTrue(document["restore"]["appop"]["restored"])
        self.assertTrue(document["restore"]["restricted"]["restored"])
        self.assertTrue(document["restore"]["accessibility"]["restored"])

        calls = "\n".join(self.calls())
        for expected in (
                "install -r",
                "appops set --uid",
                "ACCESS_RESTRICTED_SETTINGS allow",
                "settings put secure enabled_accessibility_services",
                "am start -n",
                "--method record",
                "--method ui_record",
                "--method ui_marker",
                "--method ui_sequence",
                "--method recording",
                "pull"):
            self.assertIn(expected, calls)

    def test_the_restricted_settings_grant_comes_before_enabling_the_service(self):
        self.init(restricted_package="deny", restricted_uid="deny")
        with self.make_run() as run:
            run.start()
            run.stop()
        calls = self.calls()
        grant = next(i for i, line in enumerate(calls)
                     if "ACCESS_RESTRICTED_SETTINGS allow" in line)
        enable = next(i for i, line in enumerate(calls)
                      if "settings put secure enabled_accessibility_services" in line)
        self.assertLess(grant, enable)
        record = self.document()["restore"]["restricted"]
        self.assertEqual({"package": "deny", "uid": "deny"},
                         record["previous"])
        self.assertTrue(record["restored"])
        self.assertEqual({"package": "deny", "uid": "deny"},
                         record["restored_values"])
        self.assertIn("appops set io.github.mbanucu.screenstream.app "
                      "ACCESS_RESTRICTED_SETTINGS deny", "\n".join(calls))

    def test_api_32_skips_the_restricted_settings_grant(self):
        self.init(sdk="32")
        with self.make_run() as run:
            run.start()
            run.stop()
        record = self.document()["restore"]["restricted"]
        self.assertTrue(record["skipped"])
        self.assertTrue(record["restored"])
        self.assertNotIn("ACCESS_RESTRICTED_SETTINGS", "\n".join(self.calls()))

    def test_a_mark_is_the_reply_device_ns_and_its_offset_is_arithmetic(self):
        with self.make_run() as run:
            run.start()
            mark = run.mark("ready")
            run.stop()
        self.assertEqual(BASE_NS + 1_000_000_000, mark.device_ns)
        self.assertEqual(1_000_000_000, mark.offset_ns)
        self.assertEqual(1.0, mark.offset_s)
        stored = self.document()["marks"][0]
        self.assertEqual("ready", stored["name"])
        self.assertEqual(mark.device_ns, stored["device_ns"])
        self.assertEqual(mark.offset_ns, stored["offset_ns"])
        self.assertEqual(1000.0, stored["offset_ms"])
        self.assertIsNotNone(stored["revision"])

    def test_a_sha_mismatch_is_refused_before_any_adb_call(self):
        run = self.make_run(sha256="0" * 64)
        with self.assertRaises(PinError):
            run.start()
        document = self.document()
        self.assertEqual("failed", document["state"])
        self.assertTrue(document["errors"])
        self.assertEqual([], self.calls())
        self.assertFalse((self.out / "screen.mp4").exists())

    def test_a_missing_apk_still_leaves_run_json(self):
        run = self.make_run(apk=self.root / "no-such.apk")
        with self.assertRaises(PinError):
            run.start()
        self.assertEqual("failed", self.document()["state"])
        self.assertEqual([], self.calls())

    def test_a_version_mismatch_is_refused(self):
        self.init(version="9.9.9")
        run = self.make_run()
        with self.assertRaises(PinError) as caught:
            run.start()
        self.assertIn("versionName=9.9.9", str(caught.exception))
        self.assertEqual("failed", self.document()["state"])
        self.assertNotIn("am start", "\n".join(self.calls()))

    def test_an_exception_still_finalises_restores_and_writes_run_json(self):
        self.init(
            appop_package="deny",
            appop_uid="deny",
            accessibility_services="com.example/.Other",
            accessibility_enabled="0",
        )
        run = self.make_run()
        with self.assertRaises(RuntimeError):
            with run:
                run.start()
                run.mark("before-the-failure")
                raise RuntimeError("the check failed")
        document = self.document()
        self.assertEqual("failed", document["state"])
        self.assertIn("the check failed", " ".join(document["errors"]))
        self.assertTrue((self.out / "screen.mp4").is_file())
        self.assertTrue(document["restore"]["appop"]["restored"])
        self.assertEqual({"package": "deny", "uid": "deny"},
                         document["restore"]["appop"]["previous"])
        self.assertEqual({"package": "deny", "uid": "deny"},
                         document["restore"]["appop"]["restored_values"])
        self.assertEqual("com.example/.Other",
                         document["restore"]["accessibility"]["previous"]
                         ["enabled_accessibility_services"])
        self.assertEqual("0",
                         document["restore"]["accessibility"]["previous"]
                         ["accessibility_enabled"])
        calls = "\n".join(self.calls())
        self.assertIn("settings put secure enabled_accessibility_services "
                      "com.example/.Other", calls)
        self.assertIn("settings put secure accessibility_enabled 0", calls)
        self.assertIn("appops set io.github.mbanucu.screenstream.app "
                      "PROJECT_MEDIA deny", calls)
        self.assertIn("--method recording", calls)
        self.assertIn("off:b:true", calls)
        self.assertIn("--method stop", calls)

    def test_null_settings_are_deleted_on_restore(self):
        with self.make_run() as run:
            run.start()
            run.stop()
        calls = "\n".join(self.calls())
        self.assertIn("settings delete secure enabled_accessibility_services",
                      calls)
        self.assertIn("settings delete secure accessibility_enabled", calls)
        restore = self.document()["restore"]["accessibility"]
        self.assertTrue(restore["changed"])
        self.assertTrue(restore["restored"])

    def test_ui_record_off_leaves_accessibility_alone_and_mark_is_refused(self):
        with self.make_run(ui_record=False) as run:
            run.start()
            with self.assertRaises(RunError):
                run.mark("nope")
            run.stop()
        document = self.document()
        self.assertIsNone(document["restore"]["accessibility"])
        calls = "\n".join(self.calls())
        self.assertNotIn("settings get secure", calls)
        self.assertNotIn("settings put secure", calls)
        self.assertNotIn("settings delete secure", calls)
        self.assertNotIn("--method ui_record", calls)
        self.assertNotIn("--method ui_marker", calls)
        self.assertEqual("screen.mp4", document["artifacts"]["mp4"])

    def test_a_failed_step_is_recorded_and_raised(self):
        with self.make_run() as run:
            run.start()
            with self.assertRaises(GestureError) as caught:
                run.sequence("FAIL")
            self.assertIsInstance(caught.exception.action, Action)
            self.assertEqual(1, caught.exception.action.result)
            run.stop()
        gesture = self.document()["gestures"][0]
        self.assertEqual("FAIL", gesture["instruction"])
        self.assertEqual(1, gesture["result"])
        self.assertEqual("node not found", gesture["why"])

    def test_a_refused_script_is_recorded_with_result_two(self):
        with self.make_run() as run:
            run.start()
            with self.assertRaises(GestureError) as caught:
                run.sequence("REFUSE")
            self.assertEqual(2, caught.exception.action.result)
            run.stop()
        self.assertEqual(2, self.document()["gestures"][0]["result"])

    def test_sequence_joins_instructions_and_tap_text_quotes_spaces(self):
        with self.make_run() as run:
            run.start()
            run.sequence("tap-text Continue", "wait-change 5000")
            run.tap_text("Sign in")
            run.stop()
        calls = "\n".join(self.calls())
        self.assertIn("--arg 'tap-text Continue; wait-change 5000'", calls)
        self.assertIn('tap-text "Sign in"', calls)

    def test_sequence_keeps_two_word_selectors_in_one_provider_argument(self):
        with self.make_run() as run:
            run.start()
            action = run.sequence("tap-text Settings", "wait-change 5000")
            run.stop()
        self.assertEqual(0, action.result)
        self.assertEqual(2, action.steps)
        self.assertEqual("tap-text Settings; wait-change 5000",
                         action.instruction)
        self.assertEqual(2, self.document()["gestures"][0]["steps"])
        self.assertIn("--arg 'tap-text Settings; wait-change 5000'",
                      "\n".join(self.calls()))

    def test_tap_text_keeps_a_multi_word_selector_in_one_argument(self):
        with self.make_run() as run:
            run.start()
            action = run.tap_text("Auto Start Management")
            run.stop()
        self.assertEqual(0, action.result)
        self.assertEqual(1, action.steps)
        self.assertEqual('tap-text "Auto Start Management"',
                         action.instruction)
        self.assertIn('--arg \'tap-text "Auto Start Management"\'',
                      "\n".join(self.calls()))

    def test_a_single_word_sequence_still_reaches_the_provider(self):
        with self.make_run() as run:
            run.start()
            action = run.sequence("home")
            run.stop()
        self.assertEqual(0, action.result)
        self.assertEqual(1, action.steps)
        self.assertEqual("home", action.instruction)
        self.assertIn("--method ui_sequence --arg home",
                      "\n".join(self.calls()))

    def test_sequence_passes_a_colon_bearing_script_as_one_arg(self):
        with self.make_run() as run:
            run.start()
            script = 'expect contains="2026-12-01T00:22:53Z 275789s info s"'
            action = run.sequence(script)
            run.stop()
        self.assertEqual(0, action.result)
        calls = "\n".join(self.calls())
        self.assertIn("--method ui_sequence --arg " + shlex.quote(script),
                      calls)
        self.assertNotIn("script:s:" + script, calls)

    def test_the_old_unquoted_argv_reproduces_the_phone_failure(self):
        with self.make_run() as run:
            run.start()
            done = run._exec(
                "shell", "content", "call", "--uri",
                "content://io.github.mbanucu.screenstream.control",
                "--method", "ui_sequence", "--extra",
                "script:s:home; wait-change 2000")
            run.stop()
        self.assertNotEqual(
            0, done.returncode,
            "the fake must re-split the way the phone did: the stray "
            "wait-change command has to fail the call")

    def test_a_preexisting_install_is_reinstalled_but_not_removed(self):
        self.init(installed=True)
        with self.make_run() as run:
            run.start()
            run.stop()
        calls = "\n".join(self.calls())
        self.assertIn("install -r", calls)
        self.assertNotIn("uninstall", calls)
        self.assertFalse(self.document()["restore"]["uninstalled"])

    def test_a_newer_installed_build_is_replaced_by_the_pin(self):
        # adb install -r refuses an older versionCode, and a run that names the
        # 0.4.0 APK must record with it even when 0.5.1 is already installed.
        self.init(installed=True, version="0.5.1", install_version="0.4.0")
        with self.make_run() as run:
            run.start()
            run.stop()
        calls = self.calls()
        joined = "\n".join(calls)
        self.assertIn("uninstall io.github.mbanucu.screenstream.app", joined)
        self.assertLess(
            next(i for i, line in enumerate(calls) if "uninstall" in line),
            next(i for i, line in enumerate(calls) if line.endswith(
                "install -r %s" % self.apk)),
            "the different build has to be removed before the pin is installed")
        document = self.document()
        self.assertEqual("0.5.1", document["replaced_version"])
        self.assertEqual("0.4.0", document["version"])
        self.assertEqual("stopped", document["state"])

    def test_an_install_timeout_names_the_install_and_the_screen(self):
        self.init(
            verifier="1",
            install_block=True,
            window=(
                "mCurrentFocus=Window{abc u0 "
                "com.example.launcher/com.example.launcher.MainActivity}\n"
            ),
            ui_dump=(
                '<hierarchy rotation="0"><node text="" '
                'package="com.android.systemui" bounds="[0,0][1440,3200]">'
                '<node text="Allow USB debugging?" '
                'package="com.android.systemui" '
                'bounds="[80,1200][1360,1320]" /></node></hierarchy>\n'
            ),
        )
        run = self.make_run()
        with self.assertRaises(DeviceError) as caught:
            run.start()
        message = str(caught.exception)
        self.assertIn("install -r", message)
        self.assertIn(str(self.apk), message)
        self.assertIn("com.example.launcher", message)
        self.assertIn("Allow USB debugging?", message)
        for name in ("install-1-window.txt", "install-1-ui.xml"):
            self.assertTrue((self.out / name).is_file(), name)
            self.assertIn(name, message)
        self.assertFalse((self.out / "install-2-window.txt").exists())
        self.assertEqual(1, self.fake_state()["install_attempts"])
        self.assertEqual("1", self.fake_state()["verifier"])

    def test_a_play_protect_dialog_is_tapped_by_text_and_install_retried(self):
        self.init(
            verifier="1",
            install_block=True,
            window=(
                "mCurrentFocus=Window{abc u0 "
                "com.android.vending/com.google.android.finsky.installqueue"
                ".InstallQueueActivity}\n"
            ),
            ui_dump_file=str(HERE / "fixtures" / "play-protect-dialog.xml"),
        )
        with self.make_run() as run:
            run.start()
            run.stop()
        calls = self.calls()
        joined = "\n".join(calls)
        self.assertEqual(2, joined.count(" install -r "))
        self.assertIn("input tap 360 2464", joined)
        first = next(i for i, line in enumerate(calls) if " install -r " in line)
        tap = next(i for i, line in enumerate(calls) if "input tap 360 2464" in line)
        second = next(i for i, line in enumerate(calls)
                      if i > first and " install -r " in line)
        self.assertLess(first, tap)
        self.assertLess(tap, second)
        self.assertEqual(2, self.fake_state()["install_attempts"])
        self.assertTrue(self.fake_state()["dialog_dismissed"])
        self.assertEqual("1", self.fake_state()["verifier"])
        for name in ("install-1-window.txt", "install-1-ui.xml"):
            self.assertTrue((self.out / name).is_file(), name)
        restore = self.document()["restore"]["play_protect"]
        self.assertEqual("1", restore["previous"])
        self.assertTrue(restore["restored"])

    def test_a_normal_install_reads_zeroes_and_restores_the_verifier(self):
        self.init(verifier="1")
        with self.make_run() as run:
            run.start()
            run.stop()
        calls = self.calls()
        joined = "\n".join(calls)
        self.assertEqual(1, joined.count(" install -r "))
        self.assertEqual(
            1, joined.count("settings get global verifier_verify_adb_installs"))
        self.assertEqual(
            1, joined.count(
                "settings put global verifier_verify_adb_installs 0"))
        self.assertEqual(
            1, joined.count(
                "settings put global verifier_verify_adb_installs 1"))
        read = next(i for i, line in enumerate(calls)
                    if "settings get global verifier_verify_adb_installs"
                    in line)
        zero = next(i for i, line in enumerate(calls)
                    if "settings put global verifier_verify_adb_installs 0"
                    in line)
        install = next(i for i, line in enumerate(calls)
                       if " install -r " in line)
        restore = next(i for i, line in enumerate(calls)
                       if "settings put global verifier_verify_adb_installs 1"
                       in line)
        self.assertLess(read, zero)
        self.assertLess(zero, install)
        self.assertLess(install, restore)
        self.assertEqual("1", self.fake_state()["verifier"])
        record = self.document()["restore"]["play_protect"]
        self.assertEqual("1", record["previous"])
        self.assertTrue(record["restored"])
        self.assertEqual("1", record["restored_value"])

    def test_a_failed_install_still_restores_the_verifier(self):
        self.init(verifier="1", install_fail=True)
        run = self.make_run()
        with self.assertRaises(DeviceError) as caught:
            run.start()
        self.assertIn("INSTALL_FAILED_INVALID_APK", str(caught.exception))
        calls = self.calls()
        install = next(i for i, line in enumerate(calls)
                       if " install -r " in line)
        restore = next(i for i, line in enumerate(calls)
                       if "settings put global verifier_verify_adb_installs 1"
                       in line)
        self.assertLess(install, restore)
        self.assertEqual("1", self.fake_state()["verifier"])
        record = self.document()["restore"]["play_protect"]
        self.assertTrue(record["restored"])

    def test_an_unset_verifier_is_left_unset(self):
        self.init(verifier=None)
        with self.make_run() as run:
            run.start()
            run.stop()
        self.assertIn(
            "settings delete global verifier_verify_adb_installs",
            "\n".join(self.calls()))
        self.assertIsNone(self.fake_state()["verifier"])
        record = self.document()["restore"]["play_protect"]
        self.assertEqual("null", record["previous"])
        self.assertTrue(record["restored"])

    def test_uninstall_removes_only_an_install_the_helper_made(self):
        with self.make_run(uninstall=True) as run:
            run.start()
            run.stop()
        self.assertIn("uninstall io.github.mbanucu.screenstream.app",
                      "\n".join(self.calls()))
        self.assertTrue(self.document()["restore"]["uninstalled"])

    def test_snapshot_writes_into_the_run_directory(self):
        with self.make_run() as run:
            run.start()
            path = run.snapshot("json")
            run.stop()
        self.assertEqual(self.out / "snapshot-01.json", path)
        self.assertTrue(path.is_file())
        stored = self.document()["snapshots"][0]
        self.assertEqual("snapshot-01.json", stored["path"])
        self.assertIsNotNone(stored["device_ns"])
        self.assertGreater(len(path.read_bytes()), 0)

    def test_offset_at_prefers_the_pulled_frame_sidecar(self):
        with self.make_run() as run:
            run.start()
            mark = run.mark("ready")
            run.stop()
            ref = run.offset_at(mark)
        self.assertEqual(mark.device_ns, ref.device_ns)
        self.assertEqual(1_000_000_000, ref.offset_ns)
        self.assertEqual(2, ref.number)
        self.assertEqual(1000, ref.pts_ms)
        self.assertEqual(1.0, ref.file_seconds)

    def test_a_mark_extracts_its_frame_with_ffmpeg(self):
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.skipTest("no ffmpeg; frame extraction needs one")
        fixture = self.root / "fixture.mp4"
        made = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error",
             "-f", "lavfi", "-i", "color=c=red:s=64x64:d=2",
             "-pix_fmt", "yuv420p", "-r", "2", "-y", str(fixture)],
            capture_output=True, text=True)
        if made.returncode != 0 or not fixture.is_file():
            self.skipTest("ffmpeg could not make the fixture: " + made.stderr)
        patch = mock.patch.dict(os.environ, {"FAKE_ADB_MP4": str(fixture)})
        patch.start()
        self.addCleanup(patch.stop)
        with self.make_run() as run:
            run.start()
            run.mark("ready")
            run.stop()
            frame = run.mark_frame("ready")
        self.assertTrue(frame.is_file())
        self.assertEqual(self.out / "frames" / "ready.png", frame)
        self.assertEqual("frames/ready.png",
                         self.document()["marks"][0]["frame"])

    def test_stop_is_idempotent(self):
        run = self.make_run()
        run.start()
        run.mark("once")
        run.stop()
        run.stop()
        calls = "\n".join(self.calls())
        self.assertEqual(1, calls.count("--method recording"))
        self.assertEqual(1, calls.count("--method ui_marker"))

    def test_no_recording_still_marks_without_an_offset(self):
        with self.make_run(record=False) as run:
            run.start()
            mark = run.mark("ui-only")
            run.stop()
        self.assertIsNone(mark.offset_ns)
        self.assertNotIn("--method record\n", "\n".join(self.calls()))
        self.assertIsNone(self.document()["artifacts"]["mp4"])

    def test_unknown_mark_name_is_a_frame_error(self):
        with self.make_run() as run:
            run.start()
            run.mark("yes")
            with self.assertRaises(FrameError):
                run.offset_at("no")
            run.stop()

    def test_a_context_that_never_started_writes_nothing(self):
        with self.make_run():
            pass
        self.assertFalse((self.out / "run.json").exists())
        self.assertEqual([], self.calls())

    def attach(self, **overrides):
        options = dict(
            adb=[sys.executable, str(FAKE)],
            timeout=2.0,
            poll=0.01,
        )
        options.update(overrides)
        return Run.attach(self.out, **options)

    def test_attach_resumes_an_open_run_without_touching_private_fields(self):
        first = self.make_run()
        first.start()
        first.mark("before")

        resumed = self.attach()
        self.assertEqual("running", resumed.run["state"])
        self.assertEqual("emulator-5554", resumed.serial)
        self.assertEqual([BASE_NS + 1_000_000_000],
                         [mark["device_ns"] for mark in resumed.marks])

        mark = resumed.mark("after")
        resumed.stop()

        self.assertEqual(BASE_NS + 2_000_000_000, mark.device_ns)
        document = self.document()
        self.assertEqual("stopped", document["state"])
        self.assertEqual(["before", "after"],
                         [item["name"] for item in document["marks"]])
        self.assertTrue(document["restore"]["appop"]["restored"])

    def test_attach_keeps_unknown_fields_and_a_legacy_document(self):
        first = self.make_run()
        first.start()
        document = self.document()
        del document["contract"]                       # an older client's file
        document["future"] = {"note": "kept"}
        (self.out / "run.json").write_text(
            json.dumps(document), encoding="utf-8")

        resumed = self.attach()
        self.assertEqual({"note": "kept"}, resumed.run["future"])
        self.assertEqual("running", resumed.run["state"])
        resumed.mark("after")
        resumed.stop()
        self.assertEqual({"note": "kept"}, self.document()["future"])

    def test_attach_refuses_a_missing_contract_field_by_name(self):
        with self.make_run() as run:
            run.start()
            run.stop()
        document = self.document()
        del document["apk_sha256"]
        (self.out / "run.json").write_text(
            json.dumps(document), encoding="utf-8")

        with self.assertRaises(RunStateError) as raised:
            self.attach()
        self.assertIn("apk_sha256", str(raised.exception))

    def test_attach_names_a_newer_contract_version(self):
        with self.make_run() as run:
            run.start()
            run.stop()
        document = self.document()
        document["contract"] = 99
        (self.out / "run.json").write_text(
            json.dumps(document), encoding="utf-8")

        with self.assertRaises(RunStateError) as raised:
            self.attach()
        self.assertIn("99", str(raised.exception))

    def test_a_second_stop_through_attach_is_a_no_op(self):
        with self.make_run() as run:
            run.start()
            run.mark("once")
            run.stop()
        calls = len(self.calls())

        resumed = self.attach()
        self.assertEqual("stopped", resumed.run["state"])
        self.assertEqual([BASE_NS + 1_000_000_000],
                         [mark["device_ns"] for mark in resumed.marks])
        resumed.stop()
        self.assertEqual(calls, len(self.calls()))
        with self.assertRaises(RunError):
            resumed.mark("too late")


if __name__ == "__main__":
    unittest.main()
