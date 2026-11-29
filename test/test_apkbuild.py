"""The Gradle-free build is the shared tool, vendored and pinned.

``build.sh`` used to carry its own aapt2/javac/d8/package/sign pipeline. That
pipeline now lives in termux-apkbuild, so this checks the two things a copy
makes easy to get wrong: that the vendored files are exactly the pinned release,
and that no build step grew back into ``build.sh``.
"""

from __future__ import annotations

import hashlib
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENDOR = ROOT / "third_party" / "termux-apkbuild"


class VendoredToolTests(unittest.TestCase):
    def test_the_copy_reports_the_version_it_records(self):
        version = (VENDOR / "VERSION").read_text(encoding="utf-8").strip()
        self.assertTrue(version.startswith("termux-apkbuild "), version)
        reported = subprocess.run(
            [str(VENDOR / "bin" / "apkbuild"), "version"],
            capture_output=True, text=True, check=True).stdout.strip()
        # VERSION names the project and the tool names itself; the version number
        # is what both must agree on.
        self.assertEqual("apkbuild " + version.split()[-1], reported)

    def test_the_library_carries_the_same_version(self):
        version = (VENDOR / "VERSION").read_text(encoding="utf-8").strip()
        library = (VENDOR / "lib" / "apkbuild.sh").read_text(encoding="utf-8")
        match = re.search(r"(?m)^APKBUILD_VERSION=(\S+)$", library)
        self.assertIsNotNone(match, "APKBUILD_VERSION is gone from the library")
        self.assertEqual("termux-apkbuild " + match.group(1), version)

    def test_the_checksums_match_the_two_files(self):
        sums = (VENDOR / "SHA256SUMS").read_text(encoding="utf-8").splitlines()
        self.assertEqual(2, len(sums), sums)
        for line in sums:
            digest, name = line.split()
            path = VENDOR / name
            self.assertTrue(path.is_file(), f"{name} is missing")
            self.assertEqual(digest,
                             hashlib.sha256(path.read_bytes()).hexdigest(),
                             f"{name} does not match its checksum")

    def test_the_copy_is_the_tag_and_not_a_local_edit(self):
        # A consumer must be able to restore the release: the two files are
        # byte-identical to what `apkbuild-vendor` writes from the tag, and the
        # only extra files are the pin records.
        present = sorted(path.relative_to(VENDOR).as_posix()
                         for path in VENDOR.rglob("*") if path.is_file())
        self.assertEqual(["SHA256SUMS", "VERSION", "bin/apkbuild",
                          "lib/apkbuild.sh"], present)


class BuildScriptTests(unittest.TestCase):
    def setUp(self):
        self.script = (ROOT / "build.sh").read_text(encoding="utf-8")

    def test_it_calls_the_vendored_tool(self):
        self.assertIn('third_party/termux-apkbuild/bin/apkbuild', self.script)
        self.assertIn('"$apkbuild" aar', self.script)
        self.assertIn('"$apkbuild" apk', self.script)

    def test_no_build_step_of_its_own_came_back(self):
        for command in ("aapt2 link", "d8 --", "zipalign", "apksigner sign",
                        "javac -", "keytool"):
            self.assertNotIn(command, self.script,
                             f"build.sh runs {command!r} again instead of the tool")

    def test_the_version_still_comes_from_the_catalog(self):
        # test_client checks the same line: one version for the AAR, the client
        # and the APK.
        self.assertIn("toml_value projectVersion", self.script)

    def test_the_three_modes_and_their_outputs_are_unchanged(self):
        self.assertIn("library|control-surface|apk", self.script)
        self.assertIn('"$out/$screenstream_artifact-app.apk"', self.script)

    def test_the_screenstream_pom_names_the_control_surface(self):
        self.assertIn('--dependency "io.github.mbanucu:$control_artifact:$version"',
                      self.script)

    def test_the_library_aar_has_no_generated_r_class(self):
        # Gradle's non-transitive AAR has R.txt and no R class, and CI compares
        # the two builds class by class.
        self.assertIn("--no-r-class", self.script)

    def test_ci_checks_the_pin_before_it_builds(self):
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
        self.assertLess(workflow.index("sha256sum -c"),
                        workflow.index("run: bash build.sh"),
                        "the vendored checksums are checked after the build")


class PublishTests(unittest.TestCase):
    def test_publish_still_builds_through_build_sh(self):
        # publish.sh must keep working unchanged: it calls build.sh and reads the
        # five files per artifact.
        publish = (ROOT / "publish.sh").read_text(encoding="utf-8")
        self.assertIn('bash "$here/build.sh"', publish)
        for suffix in ("aar", "pom", "sources.jar", "javadoc.jar"):
            self.assertIn(suffix, publish)


if __name__ == "__main__":
    unittest.main()
