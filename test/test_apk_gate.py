#!/usr/bin/env python3
"""The release gate: an APK without the control provider never reaches a tag.

``.github/workflows/release.yml`` builds and signs the APK for a tag, attaches
it to the draft release, and only publishes the draft after the verify job. One
workflow owns the whole transaction now (issue #62); the old standalone
``apk.yml`` no longer exists. The APK is attached as soon as ``prepare`` has
opened the draft, beside the registries (issue #94): the draft keeps it
invisible, and publication still waits for every gate.

Between the build and the attach the job parses the built manifest with
``aapt2`` and refuses one that does not declare the control provider at
``io.github.mbanucu.screenstream.control``, because the v0.2.1 asset predated
the control surface and could not answer ``content call --method status``.

This test reads the workflow as text, so it needs no YAML parser, no Android SDK
and no phone: a renamed step, a dropped check or a gate moved after the upload
fails here. ``docs/release.md`` is checked for the same promise, since the
checklist is what a maintainer follows when cutting the tag.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"
OLD_WORKFLOW = ROOT / ".github" / "workflows" / "apk.yml"
RELEASE_DOC = ROOT / "docs" / "release.md"

AUTHORITY = "io.github.mbanucu.screenstream.control"
PROVIDER = "io.github.mbanucu.screenstream.ControlProvider"
GATE_STEP = "The APK declares the control provider"
UPLOAD_STEP = "Attach to the draft release"


def workflow():
    return WORKFLOW.read_text(encoding="utf-8")


def step_body(name):
    """The lines under a job step, up to the next step, without parsing YAML."""
    match = re.search(
        r"^      - name: " + re.escape(name) + r"\n(.*?)(?=^      - name: |\Z)",
        workflow(), re.M | re.S)
    if match is None:
        raise AssertionError("apk.yml has no step named %r" % name)
    return match.group(1)


class ApkReleaseGateTests(unittest.TestCase):

    def test_the_gate_parses_the_built_manifest(self):
        body = step_body(GATE_STEP)
        # The built APK, not the tag's source tree: a tag can predate both.
        self.assertIn("out/screenstream-app.apk", body)
        self.assertIn("aapt2 dump xmltree", body)
        self.assertIn("--file AndroidManifest.xml", body)
        self.assertIn(AUTHORITY, body)
        self.assertIn(PROVIDER, body)
        # The declared class has to be in the dex the manifest is shipped with.
        self.assertIn("classes.dex", body)
        self.assertIn("set -euo pipefail", body)
        # What was found goes on the run's summary, so a failure is diagnosable.
        self.assertIn("GITHUB_STEP_SUMMARY", body)

    def test_the_gate_runs_before_the_upload(self):
        text = workflow()
        self.assertLess(text.index("Build and sign"), text.index(GATE_STEP))
        self.assertLess(text.index(GATE_STEP), text.index(UPLOAD_STEP))

    def test_the_release_checklist_refuses_an_apk_without_the_provider(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("a tag whose APK has no control provider must fail", doc)
        self.assertIn(AUTHORITY, doc)
        self.assertIn("aapt2", doc)


SIGNER_STEP = "The signer and the version are the released ones"
KEY_PIN = ROOT / "release" / "keystore.sha256"
RELEASE_CERT_SHA256 = (
    "99791f6b567bc0da493f7b3ead9a9377532fe5b2675792f686e097814349c589")


class ApkIdentityTests(unittest.TestCase):
    """The signer and version are checked, not just printed (issue #65)."""

    def test_the_pinned_certificate_is_the_known_release_certificate(self):
        # A checked-in record, not a secret that can change silently.
        self.assertEqual(KEY_PIN.read_text(encoding="utf-8").strip(),
                         RELEASE_CERT_SHA256)

    def test_the_signer_is_compared_with_the_pin(self):
        body = step_body(SIGNER_STEP)
        self.assertIn("apksigner verify --print-certs", body)
        self.assertIn("Signer #1 certificate SHA-256 digest", body)
        self.assertIn("release/keystore.sha256", body)
        self.assertIn('if [ "$signer" != "$expected_signer" ]', body)
        self.assertIn("set -euo pipefail", body)

    def test_the_badging_matches_the_tag_and_the_version_code_formula(self):
        body = step_body(SIGNER_STEP)
        self.assertIn("aapt2 dump badging", body)
        self.assertIn("versionName", body)
        self.assertIn("versionCode", body)
        self.assertIn("major * 10000 + minor * 100 + patch", body)
        self.assertIn('if [ "$name" != "$version" ]', body)
        self.assertIn('if [ "$code" != "$expected_code" ]', body)

    def test_the_code_must_be_higher_than_every_published_release(self):
        body = step_body(SIGNER_STEP)
        self.assertIn("gh release list --exclude-drafts", body)
        self.assertIn('if [ "$code" -le "$latest_code" ]', body)

    def test_the_identity_gate_runs_before_the_upload(self):
        text = workflow()
        self.assertLess(text.index("Build and sign"), text.index(SIGNER_STEP))
        self.assertLess(text.index(SIGNER_STEP), text.index(UPLOAD_STEP))

    def test_the_docs_record_the_rotation_procedure(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("release/keystore.sha256", doc)
        self.assertIn("old key can no longer update installs", doc)
        self.assertIn("uninstall", doc)


class OneReleaseTransactionTests(unittest.TestCase):
    """One workflow owns the draft, every asset and the publication (issue #62)."""

    def test_there_is_no_second_apk_workflow(self):
        self.assertFalse(OLD_WORKFLOW.exists(),
                         "the APK must be a job in release.yml, not a second workflow")

    def test_a_tag_push_is_the_automatic_entry_point(self):
        text = workflow()
        self.assertIn("on:\n  push:\n    tags: ['v*']", text)
        self.assertNotIn("  release:\n    types:", text)
        self.assertNotIn("github.event.release", text)

    def test_the_draft_comes_before_the_assets_and_publication_after_verify(self):
        text = workflow()
        draft = text.index('gh release create "$tag" --draft')
        attach = text.index(UPLOAD_STEP)
        verify = text.index("  verify:\n")
        publish = text.index('gh release edit "$tag" --draft=false')
        self.assertLess(draft, attach)
        self.assertLess(attach, verify)
        self.assertLess(verify, publish)

    def test_each_stage_waits_for_the_stage_it_uses(self):
        text = workflow()
        # apk needs prepare only: it runs beside the registries (issue #94).
        self.assertIn("needs: [prepare, maven-central]\n", text)
        self.assertIn("needs: [prepare, apk]\n", text)
        self.assertIn("needs: [prepare, maven-central, pypi, apk]\n", text)
        self.assertIn("needs: [prepare, verify]\n", text)
        apk = re.search(r"(?m)^  apk:\n(.*?)^    steps:", text, re.S).group(1)
        self.assertIn("needs: [prepare]\n", apk)

    def test_a_manual_dispatch_keeps_the_gates(self):
        text = workflow()
        self.assertIn("workflow_dispatch:", text)
        self.assertIn("description: 'Existing tag to backfill", text)
        # A dispatch still goes through prepare, the APK gates and verify.
        self.assertIn("inputs.target == 'apk'", text)


if __name__ == "__main__":
    unittest.main()
