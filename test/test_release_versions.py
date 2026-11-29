#!/usr/bin/env python3
"""The release script keeps the version and the install examples together.

``tools/release.sh`` writes one version into the catalog, the client, the README
and ``docs/library.md``. These tests run its dry-run bump against a scratch tree,
so the replacement rules are exercised without touching this checkout, and check
that the checked-in examples already name the catalog version (issue #68).
"""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "release.sh"
README = ROOT / "README.md"
LIBRARY_DOC = ROOT / "docs" / "library.md"


def catalog_version():
    text = (ROOT / "gradle" / "libs.versions.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^projectVersion\s*=\s*"([^"]+)"', text)
    if match is None:
        raise AssertionError("libs.versions.toml has no projectVersion")
    return match.group(1)


class InstallExampleTests(unittest.TestCase):
    """A version that disagrees with the docs' examples fails CI."""

    def test_the_readme_names_the_catalog_version(self):
        version = catalog_version()
        text = README.read_text(encoding="utf-8")
        self.assertIn('implementation("io.github.mbanucu:screenstream:%s")' % version,
                      text)
        self.assertNotIn("#68", text,
                         "the release script has landed; drop the issue pointer")

    def test_the_library_examples_name_the_catalog_version(self):
        version = catalog_version()
        text = LIBRARY_DOC.read_text(encoding="utf-8")
        for expected in (
            "out/screenstream-%s.aar" % version,
            "out/android-control-surface-%s.*" % version,
            'files("libs/screenstream-%s.aar")' % version,
            'implementation("io.github.mbanucu:screenstream:%s")' % version,
            'implementation("io.github.mbanucu:android-control-surface:%s")' % version,
        ):
            self.assertIn(expected, text)

    def test_the_client_names_the_catalog_version(self):
        version = catalog_version()
        text = (ROOT / "client" / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn('version = "%s"' % version, text)

    def test_the_docs_index_does_not_pin_a_version(self):
        text = (ROOT / "docs" / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("#68", text)
        self.assertNotIn(catalog_version(), text)


class DryRunBumpTests(unittest.TestCase):
    """The script's replacement rules, exercised on a scratch checkout."""

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        (self.root / "gradle").mkdir()
        (self.root / "client").mkdir()
        (self.root / "docs").mkdir()
        (self.root / "gradle" / "libs.versions.toml").write_text(
            '[versions]\nprojectVersion = "0.3.0"\n', encoding="utf-8")
        (self.root / "client" / "pyproject.toml").write_text(
            '[project]\nname = "screenstream-client"\nversion = "0.3.0"\n',
            encoding="utf-8")
        (self.root / "README.md").write_text(
            '| The library | `implementation("io.github.mbanucu:screenstream:0.3.0")` |\n',
            encoding="utf-8")
        (self.root / "docs" / "library.md").write_text(
            "bash build.sh    # out/screenstream-0.3.0.aar\n"
            "                 # and the dependency, out/android-control-surface-0.3.0.*\n"
            '    implementation(files("libs/screenstream-0.3.0.aar"))\n'
            '    //   implementation("io.github.mbanucu:screenstream:0.3.0")\n'
            '    implementation("io.github.mbanucu:android-control-surface:0.3.0")\n'
            "0.3.0 is the exception on the metadata: it went out from build.sh,\n"
            "so `io.github.mbanucu:screenstream:0.3.0` stays in this history.\n",
            encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def run_script(self, *arguments, version="0.4.0"):
        env = os.environ.copy()
        env["RELEASE_ROOT"] = str(self.root)
        return subprocess.run(
            ["bash", str(SCRIPT), version, *arguments],
            capture_output=True, text=True, timeout=60, env=env)

    def read(self, name):
        return (self.root / name).read_text(encoding="utf-8")

    def test_a_dry_run_bumps_every_release_surface(self):
        done = self.run_script("--dry-run")
        self.assertEqual(0, done.returncode, done.stderr)
        self.assertIn('projectVersion = "0.4.0"', self.read("gradle/libs.versions.toml"))
        self.assertIn('version = "0.4.0"', self.read("client/pyproject.toml"))
        self.assertIn("screenstream:0.4.0", self.read("README.md"))
        library = self.read("docs/library.md")
        self.assertIn("out/screenstream-0.4.0.aar", library)
        self.assertIn("out/android-control-surface-0.4.0.*", library)
        self.assertIn('files("libs/screenstream-0.4.0.aar")', library)
        self.assertIn("io.github.mbanucu:screenstream:0.4.0", library)
        self.assertIn("io.github.mbanucu:android-control-surface:0.4.0", library)

    def test_the_dry_run_does_not_rewrite_history(self):
        done = self.run_script("--dry-run")
        self.assertEqual(0, done.returncode, done.stderr)
        library = self.read("docs/library.md")
        self.assertIn("0.3.0 is the exception on the metadata", library)
        self.assertIn("`io.github.mbanucu:screenstream:0.3.0` stays in this history",
                      library)

    def test_a_dry_run_uploads_nothing(self):
        done = self.run_script("--dry-run")
        self.assertEqual(0, done.returncode, done.stderr)
        for forbidden in ("gh release", "gh api", "git tag", "git push", "gradlew"):
            self.assertNotIn(forbidden, done.stdout)
        self.assertIn("would run the host tests", done.stdout)
        self.assertNotIn("== building", done.stdout)

    def test_a_bad_version_is_refused_before_any_write(self):
        before = self.read("gradle/libs.versions.toml")
        done = self.run_script(version="0.4")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("major.minor.patch", done.stderr)
        self.assertEqual(before, self.read("gradle/libs.versions.toml"))

    def test_an_older_version_is_refused(self):
        done = self.run_script(version="0.2.1")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("older than the catalog", done.stderr)

    def test_the_same_version_is_refused(self):
        done = self.run_script(version="0.3.0")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("already says", done.stderr)

    def test_tag_only_needs_the_catalog_to_already_say_the_version(self):
        done = self.run_script("--tag-only", version="0.4.0")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("--tag-only needs the catalog", done.stderr)

    def test_tag_only_and_branch_are_mutually_exclusive(self):
        done = self.run_script("--tag-only", "--branch", version="0.4.0")
        self.assertNotEqual(0, done.returncode)
        self.assertIn("cannot be combined", done.stderr)


class ReleaseDocsTests(unittest.TestCase):
    def test_the_runbook_documents_the_script_and_the_changelog_choice(self):
        doc = " ".join((ROOT / "docs" / "release.md").read_text(
            encoding="utf-8").split())
        for phrase in ("tools/release.sh", "--dry-run", "--branch",
                       "--tag-only", "test/test_release_versions.py",
                       "The generated notes are the changelog",
                       "no separate `CHANGELOG.md`"):
            self.assertIn(phrase, doc)


if __name__ == "__main__":
    unittest.main()
