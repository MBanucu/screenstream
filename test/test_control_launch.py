#!/usr/bin/env python3
"""Host-side checks for the launch phase of a control ``start``.

No phone: ``LaunchGate`` is plain Java with the clock passed in, so a probe drives
the fail-fast bound, the reset between starts and the older-API fallback. The
provider and the consent activity are checked for the wiring that makes the state
machine reachable, and the two pages are checked for the new reason.

The point of the change is that a blocked background launch is not called an
unanswered dialog: the activity never resumes, and the reply says so.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAIN = ROOT / "src" / "main" / "java" / "io" / "github" / "mbanucu" / "screenstream"
GATE = MAIN / "LaunchGate.java"
PROVIDER = MAIN / "ControlProvider.java"
ACTIVITY = MAIN / "ScreenStreamActivity.java"
PROBE = (ROOT / "test" / "java" / "io" / "github" / "mbanucu" / "screenstream"
         / "LaunchGateProbe.java")
APP_DOC = ROOT / "docs" / "app.md"
CONTRACT = ROOT / "docs" / "control-surface.md"


class LaunchGateTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.javac = shutil.which("javac")
        cls.java = shutil.which("java")
        if not cls.javac or not cls.java:
            raise unittest.SkipTest("no JDK on PATH; the launch gate probe needs javac and java")
        cls.tmp = tempfile.TemporaryDirectory(prefix="screenstream-launch-gate-")
        classes = Path(cls.tmp.name) / "classes"
        classes.mkdir()
        compiled = subprocess.run(
            [cls.javac, "--release", "17", "-d", str(classes), str(GATE), str(PROBE)],
            capture_output=True, text=True)
        if compiled.returncode != 0:
            raise AssertionError("javac failed:\n" + compiled.stdout + compiled.stderr)
        cls.probe = subprocess.run(
            [cls.java, "-cp", str(classes),
             "io.github.mbanucu.screenstream.LaunchGateProbe"],
            capture_output=True, text=True)
        if cls.probe.returncode != 0:
            raise AssertionError("probe failed:\n" + cls.probe.stdout + cls.probe.stderr)
        cls.provider = PROVIDER.read_text(encoding="utf-8")
        cls.activity = ACTIVITY.read_text(encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def test_the_probe_checked_the_bound(self):
        self.assertIn("launch gate checked", self.probe.stdout)
        self.assertIn("launch_bound_ms=5000", self.probe.stdout)
        self.assertIn("enforced_from_sdk=29", self.probe.stdout)
        self.assertIn("reason=launch_blocked", self.probe.stdout)

    def test_the_bound_is_well_under_the_consent_timeout(self):
        self.assertIn("launch_bound_ms=5000", self.probe.stdout)
        # The start timeout is measured in seconds, not the launch bound: a
        # blocked launch must not consume the whole first-frame budget.
        self.assertIn("START_TIMEOUT_MS = 20_000", self.provider)
        self.assertLess(5_000, 20_000)

    def test_the_activity_reports_its_resume(self):
        on_resume = self.activity.split("protected void onResume()", 1)
        self.assertEqual(2, len(on_resume), "ScreenStreamActivity has no onResume")
        self.assertIn("LaunchGate.resumed()", on_resume[1].split("}", 1)[0])

    def test_the_provider_watches_the_launch_before_it_checks_the_deadline(self):
        source = self.provider
        self.assertIn("LaunchGate.bound(timeout)", source)
        self.assertIn("Build.VERSION.SDK_INT >= LaunchGate.ENFORCED_FROM_SDK", source)
        self.assertIn("LaunchGate.begin()", source)
        self.assertIn("LaunchGate.opened(SystemClock.elapsedRealtime())", source)
        self.assertIn("LaunchGate.blocked(now, launchBound)", source)
        self.assertIn("LaunchGate.end()", source)
        self.assertIn("launchBlocked(context, port, launchBound)", source)
        self.assertIn('append(body, "reason", LaunchGate.LAUNCH_BLOCKED)', source)
        self.assertIn("ScreenStream.failureReport(port, LaunchGate.why(boundMs))", source)
        blocked = source.index("LaunchGate.blocked(now, launchBound)")
        deadline = source.index("if (now >= deadline)")
        self.assertLess(blocked, deadline,
                        "a blocked launch is only noticed after the consent timeout")

    def test_the_reply_keeps_the_foreground_command_and_grants_visible(self):
        source = self.provider
        self.assertIn("LaunchGate.command(Grant.packageName(context))", source)
        self.assertIn("LaunchGate.detail()", source)
        self.assertIn('append(body, "appop", appOp)', source)
        self.assertIn("withGrant(body, context)", source)

    def test_the_docs_name_the_new_reason_and_the_foreground_route(self):
        app = APP_DOC.read_text(encoding="utf-8")
        self.assertIn("reason=launch_blocked", app)
        self.assertIn("state=failed", app)
        self.assertIn("visible app", app)
        self.assertIn("am start", app)
        contract = CONTRACT.read_text(encoding="utf-8")
        self.assertIn("launch_blocked", contract)


if __name__ == "__main__":
    unittest.main()
