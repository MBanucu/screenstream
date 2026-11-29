#!/usr/bin/env python3
"""Host-side checks for the gesture grammar, runner and control replies.

No phone and no Android: the parser, the selector match, the sequence loop and
the serialising gate are plain ``java.*``, so a Java probe runs scripts against a
fake tree and clock. The probe checks the grammar against the capture app's
cases, a refused coordinate, a failed instruction and its revision, a script the
parser rejects before anything runs, the one-at-a-time rules, and the
``ui_tap``/``ui_swipe``/``ui_sequence`` replies; this file parses the
``actions.jsonl`` it leaves behind and the summary, so the JSON row is checked by
a consumer and not only by the Java writer.
"""

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI_SOURCES = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui"
CONTROL_SOURCES = ROOT / "android-control-surface" / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "control"
PROBE = (ROOT / "test" / "java" / "io" / "github" / "mbanucu" / "screenstream" / "ui"
         / "UiGestureProbe.java")

# The Android-free half of both modules. UiService and UI need android.jar and
# are compiled by the Android build, not here.
PURE_UI = ("UiFormat.java", "UiTrigger.java", "UiNode.java", "UiSnapshot.java",
           "XmlEncoder.java", "JsonEncoder.java", "TextEncoder.java",
           "UiEncoders.java", "UiEvent.java", "UiEventRing.java", "UiFiles.java",
           "UiRecorder.java", "UiMethods.java", "UiWire.java", "UiServer.java",
           "UiClient.java",
           "UiAction.java", "UiSelector.java", "UiInstruction.java", "UiSequence.java",
           "UiOutcome.java", "UiGestureGate.java", "UiSequenceRunner.java")
PURE_CONTROL = ("Args.java", "Reply.java", "ControlContract.java")


class UiGestureTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the UI gesture probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-ui-gesture-")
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
             "io.github.mbanucu.screenstream.ui.UiGestureProbe", str(cls.output)],
            capture_output=True, text=True, timeout=120)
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

    def test_probe_says_what_it_checked(self):
        self.assertIn("grammar, selectors", self.probe.stdout)
        self.assertIn("dispatch order, bounds, failure revision", self.probe.stdout)
        self.assertIn("serialisation, timeout, busy and replies", self.probe.stdout)

    def test_the_grammar_matches_the_capture_app(self):
        self.assertEqual("17", self.summary["parser_steps"])
        self.assertEqual("Alice Smith", self.summary["parser_text"])
        self.assertEqual('wait-gone "id=card text=hotel"',
                         self.summary["parser_quoted"])
        self.assertGreaterEqual(int(self.summary["parser_refusals"]), 16)

    def test_the_read_side_text_helper_has_no_gesture_overload(self):
        """The id copy must stay a read, not an ACTION_SET_TEXT.

        ``UiService.node()`` copies a node's id with
        ``text(node.getViewIdResourceName())``. That getter returns ``String``,
        while ``getText()``, ``getClassName()`` and the others return
        ``CharSequence``. A gesture method ``String text(String)`` beside the
        read helper ``text(CharSequence)`` therefore wins the id call by
        overload resolution: every read would dispatch an accessibility action
        and the id would become the gesture's failure sentence. Keep ``text``
        reserved for the read side and type through ``typeText``.
        """
        source = (UI_SOURCES / "UiService.java").read_text(encoding="utf-8")
        self.assertNotRegex(
            source,
            r"\bString\s+text\s*\(\s*(?:final\s+)?String\b",
            "UiService declares a String text(String) overload; "
            "getViewIdResourceName() returns String, so it would capture the "
            "id mapping and dispatch ACTION_SET_TEXT during a read")
        self.assertRegex(source,
                         r"\bstatic\s+String\s+text\s*\(\s*CharSequence\b")
        self.assertIn("text(node.getViewIdResourceName())", source)
        self.assertIn("String typeText(String value)", source)

    def test_the_text_instruction_types_through_the_renamed_method(self):
        runner = (UI_SOURCES / "UiSequenceRunner.java").read_text(encoding="utf-8")
        service = (UI_SOURCES / "UiService.java").read_text(encoding="utf-8")
        # The wire and the grammar still say "text"; only the internal gesture
        # method moved out of the read helper's name.
        self.assertIn('case "text":', runner)
        self.assertIn("driver.typeText(step.arg(0))", runner)
        self.assertNotIn("driver.text(", runner)
        self.assertIn("return UiService.this.typeText(value);", service)
        self.assertEqual("Alice", self.summary["typed_text"])
        self.assertEqual("1", self.summary["typed_count"])

    def test_one_selector_is_several_matchers_on_one_node(self):
        self.assertEqual("yes", self.summary["selector_same_node"])
        self.assertEqual("yes", self.summary["selector_full_id"])
        self.assertEqual("text,contains,id,desc,class,xml",
                         self.summary["selector_operators"])

    def test_a_successful_script_stamps_every_instruction(self):
        self.assertEqual("0", self.summary["ok_result"])
        self.assertEqual("5", self.summary["ok_steps"])
        self.assertEqual("41", self.summary["ok_revision"])
        self.assertEqual("5", self.summary["ok_actions"])

    def test_a_failed_instruction_names_itself_and_the_revision(self):
        self.assertEqual("1", self.summary["fail_result"])
        self.assertEqual("2", self.summary["fail_step"])
        self.assertEqual("expect text=Missing", self.summary["fail_instruction"])
        self.assertIn("does not hold", self.summary["fail_why"])
        self.assertEqual("41", self.summary["fail_revision"])
        self.assertEqual("expect text=Missing — failed", self.summary["fail_detail"])

    def test_a_coordinate_outside_the_screen_is_refused(self):
        self.assertEqual("1", self.summary["outside_result"])
        self.assertIn("outside the screen bounds 1080x2400",
                      self.summary["outside_why"])
        self.assertEqual("0", self.summary["outside_strokes"])
        self.assertEqual("both ends", self.summary["swipe_checked"])

    def test_a_sliding_target_has_to_hold_still(self):
        self.assertEqual("2", self.summary["steady_probes"])

    def test_two_gestures_never_overlap_and_a_silent_one_times_out(self):
        self.assertEqual("1", self.summary["gate_concurrent"])
        self.assertIn("gesture timeout after 50 ms",
                      self.summary["gate_timeout_why"])
        self.assertEqual("1", self.summary["gate_dispatch_count"])

    def test_a_second_script_is_refused_not_interleaved(self):
        self.assertIn("result=2", self.summary["busy_result"])
        self.assertIn("a sequence is already running", self.summary["busy_result"])
        self.assertIn("result=0", self.summary["busy_first"])

    def test_the_control_replies_carry_the_result_and_revision(self):
        self.assertEqual("0", self.summary["ui_tap_result"])
        self.assertEqual("41", self.summary["ui_tap_revision"])
        self.assertIn("result=1", self.summary["ui_tap_outside"])
        self.assertIn("result=2", self.summary["ui_off_why"])
        self.assertIn("accessibility off", self.summary["ui_off_why"])
        self.assertIn("step=2", self.summary["ui_sequence_fail"])
        self.assertIn("instruction=expect text=Missing",
                      self.summary["ui_sequence_fail"])

    def test_a_rejected_script_names_the_instruction_it_could_not_parse(self):
        reply = self.summary["parse_fail_reply"]
        self.assertIn("result=2", reply)
        self.assertIn("state=failed", reply)
        self.assertIn("step=2", reply)
        self.assertIn("steps=4", reply)
        self.assertIn("instruction=wait 1000", reply)
        self.assertIn("why=1000 is no matcher", reply)
        self.assertIn("revision=0", reply)
        self.assertEqual("0", self.summary["parse_fail_dispatched"],
                         "a refused script dispatched an instruction")

    def test_actions_jsonl_is_one_four_key_object_per_instruction(self):
        directory = Path(self.summary["actions_dir"])
        lines = [line for line in (directory / "actions.jsonl").read_text(
            encoding="utf-8").splitlines() if line]
        self.assertTrue(lines)
        for line in lines:
            action = json.loads(line)
            self.assertEqual(["start_ns", "end_ns", "kind", "detail"],
                             list(action))
            self.assertIsInstance(action["start_ns"], int)
            self.assertIsInstance(action["end_ns"], int)
            self.assertGreaterEqual(action["end_ns"], action["start_ns"])
            self.assertIsInstance(action["kind"], str)
            self.assertIsInstance(action["detail"], str)
        kinds = [json.loads(line)["kind"] for line in lines]
        self.assertIn("tap", kinds)
        self.assertIn("swipe", kinds)


if __name__ == "__main__":
    unittest.main()
