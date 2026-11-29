#!/usr/bin/env python3
"""The Maven job publishes the Gradle layout, not the five-file one.

0.3.0 went out from ``build.sh``'s layout, which has no ``.module``, while
0.2.0 was published from the Gradle layout to carry it (issue #72). The release
workflow must set ``GRADLE_PUBLISH=1`` so a Gradle consumer gets the module
metadata again, and the control surface must still be published first: the root
POM names it, so Central must already have it.

This test reads the workflow as text, like ``test_apk_gate.py``: no YAML parser,
no Gradle and no network.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
RELEASE_DOC = ROOT / "docs" / "release.md"
LIBRARY_DOC = ROOT / "docs" / "library.md"

PUBLISH_STEP = "Publish"


def workflow():
    return WORKFLOW.read_text(encoding="utf-8")


def step_body(name):
    """The lines under a job step, up to the next step, without parsing YAML."""
    match = re.search(
        r"^      - name: " + re.escape(name) + r"\n(.*?)(?=^      - name: |\Z)",
        workflow(), re.M | re.S)
    if match is None:
        raise AssertionError("release.yml has no step named %r" % name)
    return match.group(1)


class ReleaseWorkflowTests(unittest.TestCase):
    def test_the_publish_step_uses_the_gradle_layout(self):
        body = step_body(PUBLISH_STEP)
        self.assertIn('GRADLE_PUBLISH: "1"', body,
                      "the Maven bundle must be the six-file Gradle layout with .module")

    def test_control_surface_is_published_before_screenstream(self):
        body = step_body(PUBLISH_STEP)
        dependency = body.index("publish_one android-control-surface")
        root = body.index("publish_one screenstream")
        self.assertLess(dependency, root,
                        "Central needs android-control-surface before screenstream's POM names it")

    def test_a_publication_waits_for_published_before_the_next(self):
        body = step_body(PUBLISH_STEP)
        self.assertIn("bash publish.sh --wait", body)
        self.assertIn("already-published", body)

    def test_docs_name_the_gradle_layout(self):
        for page in (RELEASE_DOC, LIBRARY_DOC):
            text = page.read_text(encoding="utf-8")
            self.assertIn("GRADLE_PUBLISH", text,
                          "%s must say how .module reaches Central" % page.name)
            self.assertIn(".module", text,
                          "%s must name the module metadata" % page.name)


FINGERPRINT_FILE = ROOT / "release" / "gpg-fingerprint"
RELEASE_FINGERPRINT = "2FDFEB31D3D8DE78F3411F97ED7C9674D046992C"
FINGERPRINT_STEP = "The imported key is the release key"


def job_body(name):
    """The lines under a job, up to the next top-level job or the file's end."""
    match = re.search(
        r"^  " + re.escape(name) + r":\n(.*?)(?=^  [a-z][a-z-]*:\n|\Z)",
        workflow(), re.M | re.S)
    if match is None:
        raise AssertionError("release.yml has no job named %r" % name)
    return match.group(1)


class ReleaseScopeTests(unittest.TestCase):
    """Serialized, bounded and least-privilege runs (issue #67)."""

    def test_release_runs_are_serialized_not_cancelled(self):
        text = workflow()
        self.assertIn("concurrency:\n  group: release\n  cancel-in-progress: false",
                      text)

    def test_every_job_is_bounded(self):
        for name in ("maven-central", "pypi"):
            self.assertRegex(job_body(name), r"(?m)^    timeout-minutes: [1-9][0-9]*$")

    def test_the_maven_secrets_are_scoped_to_the_maven_environment(self):
        body = job_body("maven-central")
        self.assertIn("environment: maven", body)
        self.assertIn("${{ secrets.SIGNING_KEY }}", body)
        self.assertIn("${{ secrets.MAVEN_CENTRAL_PASSWORD }}", body)
        pypi = job_body("pypi")
        self.assertNotIn("secrets.SIGNING_KEY", pypi)
        self.assertNotIn("secrets.MAVEN_CENTRAL_PASSWORD", pypi)

    def test_the_release_key_is_pinned(self):
        self.assertEqual(FINGERPRINT_FILE.read_text(encoding="utf-8").strip(),
                         RELEASE_FINGERPRINT)
        body = step_body(FINGERPRINT_STEP)
        self.assertIn("release/gpg-fingerprint", body)
        self.assertIn('if [ "$imported" != "$pinned" ]', body)
        self.assertIn("PGP_KEY", body)
        # Before the build and the upload, not at the portal.
        text = workflow()
        self.assertLess(text.index("Import the signing key"),
                        text.index(FINGERPRINT_STEP))
        self.assertLess(text.index(FINGERPRINT_STEP),
                        text.index("\n      - name: Publish\n"))

    def test_the_default_token_is_read_only(self):
        text = workflow()
        head, _, tail = text.partition("concurrency:")
        self.assertIn("permissions:\n  contents: read", head)
        # contents: write is scoped to the jobs that write the release: the
        # draft, the asset attach, and the final publication.
        for name in ("prepare", "apk", "verify", "publish-release"):
            self.assertIn("contents: write", job_body(name), name)
        for name in ("maven-central", "pypi"):
            self.assertNotIn("contents: write", job_body(name), name)
        # id-token: write is PyPI trusted publishing only.
        pypi = job_body("pypi")
        self.assertIn("id-token: write", pypi)
        self.assertNotIn("id-token: write", job_body("maven-central"))

    def test_docs_record_the_serialization_and_key_pin(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("cancel-in-progress: false", doc)
        self.assertIn("timeout-minutes", doc)
        self.assertIn("release/gpg-fingerprint", doc)
        self.assertIn(RELEASE_FINGERPRINT, doc)


if __name__ == "__main__":
    unittest.main()
