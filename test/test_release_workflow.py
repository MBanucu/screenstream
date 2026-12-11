#!/usr/bin/env python3
"""The Maven job publishes the Gradle layout, not the five-file one.

0.3.0 went out from ``build.sh``'s layout, which has no ``.module``, while
0.2.0 was published from the Gradle layout to carry it (issue #72). The release
workflow must set ``GRADLE_PUBLISH=1`` so a Gradle consumer gets the module
metadata again. Both artifacts are uploaded first and their deployments are then
watched in one wait loop (issue #93): the control surface is still uploaded
before screenstream, but the job no longer spends two full propagation waits in
sequence.

This test reads the workflow as text, like ``test_apk_gate.py``: no YAML parser,
no Gradle and no network.
"""

import json
import re
import subprocess
import sys
import tempfile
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

    def test_publish_creates_out_before_it_logs_into_it(self):
        # The Gradle branch redirects its log into $out before Gradle runs and
        # out/ is gitignored; v0.5.0 died on a fresh checkout because of it.
        text = (ROOT / "publish.sh").read_text(encoding="utf-8")
        created = text.index('mkdir -p "$out"')
        redirected = text.index('gradle_log=$out/')
        self.assertLess(created, redirected,
                        "publish.sh must create $out before the Gradle log redirect")

    def test_both_uploads_precede_one_combined_wait(self):
        body = step_body(PUBLISH_STEP)
        dependency = body.index(
            "ARTIFACT=android-control-surface bash publish.sh --upload")
        root = body.index("ARTIFACT=screenstream bash publish.sh --upload")
        wait = body.index("bash publish.sh --wait")
        self.assertLess(dependency, root,
                        "the control surface is still uploaded first")
        self.assertLess(root, wait,
                        "both uploads must precede the combined wait")
        # Nothing waits between the uploads: the deployments are watched together.
        self.assertNotIn("--wait", body[dependency:root])
        self.assertEqual(1, body.count("bash publish.sh --wait"),
                         "one wait loop covers both deployments")

    def test_the_combined_wait_handles_every_deployment(self):
        body = step_body(PUBLISH_STEP)
        self.assertIn("pending=()", body)
        self.assertIn('pending+=("$control")', body)
        self.assertIn('pending+=("$screen")', body)
        self.assertIn('"${pending[@]}"', body)
        self.assertIn("already-published", body)
        self.assertIn("both artifacts are already published; skipping the wait",
                      body)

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


TAG_STEP = "The tag is annotated and on main"
GREEN_STEP = "The tagged commit is green"
PROTECT_SCRIPT = ROOT / "tools" / "protect-tags.sh"


class TagProvenanceTests(unittest.TestCase):
    """A release tag is protected and its commit already passed the gates (#66)."""

    def test_the_tag_must_be_annotated_and_on_main(self):
        body = step_body(TAG_STEP)
        self.assertIn('git cat-file -t "refs/tags/$tag"', body)
        self.assertIn('"$object" != "tag"', body)
        self.assertIn("git merge-base --is-ancestor", body)
        self.assertIn("origin/main", body)
        self.assertIn("refs/heads/main|refs/tags/v*", body)
        self.assertIn("refs/tags/$tag", body)

    def test_the_tagged_commit_needs_ci_and_emulator_success(self):
        body = step_body(GREEN_STEP)
        self.assertIn("gh run list --workflow \"$workflow.yml\" --commit \"$sha\"", body)
        self.assertIn("for workflow in ci emulator-e2e", body)
        self.assertIn('select(.status == "completed" and .conclusion == "success")',
                      body)
        self.assertIn('if [ "${runs:-0}" -lt 1 ]', body)

    def test_provenance_is_checked_before_the_draft_and_before_anything_publishes(self):
        text = workflow()
        draft = text.index('gh release create "$tag" --draft')
        publish = text.index('gh release edit "$tag" --draft=false')
        for step in (TAG_STEP, GREEN_STEP):
            self.assertLess(text.index("\n      - name: " + step + "\n"), draft)
            self.assertLess(text.index("\n      - name: " + step + "\n"), publish)

    def test_prepare_can_read_action_runs(self):
        self.assertIn("actions: read", job_body("prepare"))

    def test_the_tag_ruleset_is_checked_in_and_blocks_updates_and_deletions(self):
        script = PROTECT_SCRIPT.read_text(encoding="utf-8")
        self.assertIn('"target": "tag"', script)
        self.assertIn('"refs/tags/v*"', script)
        self.assertIn('{"type": "update"}', script)
        self.assertIn('{"type": "deletion"}', script)
        self.assertIn('"bypass_actors": []', script)

    def test_the_docs_record_the_tag_and_provenance_rule(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("protect release tags", doc)
        self.assertIn("tools/protect-tags.sh", doc)
        self.assertIn("git merge-base --is-ancestor", doc)
        self.assertIn("emulator-e2e", doc)
        self.assertIn("v0.2.1", doc)


MAVEN_VERIFY_STEP = "The Maven artifacts are resolvable"
CLIENT_VERIFY_STEP = "The published client installs and runs"
APK_VERIFY_STEP = "The downloaded APK verifies"


class FetchBackVerificationTests(unittest.TestCase):
    """The verify job reads back what the registries and release serve (#63)."""

    def test_maven_coordinates_and_the_dependency_version_are_resolved(self):
        body = step_body(MAVEN_VERIFY_STEP)
        self.assertIn("https://repo1.maven.org/maven2/io/github/mbanucu", body)
        self.assertIn("maven-metadata.xml", body)
        for name in ("android-control-surface", "screenstream"):
            self.assertIn(name, body)
        for suffix in (".aar", ".pom", "-sources.jar", "-javadoc.jar"):
            self.assertIn('"$artifact-$version%s"' % suffix, body)
        self.assertIn("check_pom.py", body)
        self.assertIn("the POM names android-control-surface", body)
        self.assertIn('return 1', body)  # a bounded retry, then a real failure
        self.assertIn("GITHUB_STEP_SUMMARY", body)

    def test_the_client_is_downloaded_installed_and_every_script_runs(self):
        body = step_body(CLIENT_VERIFY_STEP)
        self.assertIn("pip\" download --quiet --no-deps", body)
        self.assertIn("screenstream-client==$version", body)
        self.assertIn('python3 -m venv "$venv"', body)
        for command in ("screenstream-stream", "screenstream-fmp4", "screenstream-ui"):
            self.assertIn(command, body)
        self.assertIn("--help", body)
        self.assertIn("GITHUB_STEP_SUMMARY", body)

    def test_the_downloaded_apk_checks_its_checksum_and_manifest(self):
        body = step_body(APK_VERIFY_STEP)
        self.assertIn('gh release download "$tag"', body)
        self.assertIn("--pattern \"screenstream-$version.apk*\"", body)
        self.assertIn('sha256sum -c "screenstream-$version.apk.sha256"', body)
        self.assertIn("apksigner verify --print-certs", body)
        self.assertIn("release/keystore.sha256", body)
        self.assertIn("aapt2 dump badging", body)
        self.assertIn("versionName", body)
        self.assertIn("ControlProvider", body)
        self.assertIn("GITHUB_STEP_SUMMARY", body)

    def test_verification_runs_after_the_apk_and_before_publication(self):
        text = workflow()
        apk = text.index("  apk:\n")
        verify = text.index("  verify:\n")
        publish = text.index("  publish-release:\n")
        self.assertLess(apk, verify)
        self.assertLess(verify, publish)
        verify_start = text.index("  verify:\n")
        publish_start = text.index("  publish-release:\n")
        for step in (MAVEN_VERIFY_STEP, CLIENT_VERIFY_STEP, APK_VERIFY_STEP):
            at = text.index("\n      - name: " + step + "\n")
            self.assertGreater(at, verify_start)
            self.assertLess(at, publish_start)

    def test_the_verify_job_is_bounded_for_the_retries(self):
        self.assertRegex(job_body("verify"), r"(?m)^    timeout-minutes: (1[5-9]|[2-9][0-9])$")


EMULATOR_SCRIPT = ROOT / "ci" / "release-emulator-e2e.sh"
EMULATOR_GATE_SCRIPT = ROOT / "ci" / "emulator-e2e.sh"


class ReleasedApkEmulatorTests(unittest.TestCase):
    """The released asset installs, updates and captures on the emulator (#64)."""

    def test_the_job_downloads_the_draft_and_checks_its_checksum(self):
        body = job_body("emulator")
        self.assertIn('gh release download "$TAG"', body)
        self.assertIn('--pattern "screenstream-$VERSION.apk*"', body)
        self.assertIn('sha256sum -c "screenstream-$VERSION.apk.sha256"', body)

    def test_the_job_updates_over_the_previous_release(self):
        body = job_body("emulator")
        self.assertIn("gh release list --exclude-drafts", body)
        self.assertIn("PREVIOUS_APK", body)
        self.assertIn("--previous-apk", EMULATOR_SCRIPT.read_text(encoding="utf-8"))

    def test_the_job_reuses_the_post_merge_avd(self):
        body = job_body("emulator")
        self.assertIn("reactivecircus/android-emulator-runner@v2", body)
        self.assertIn("api-level: 35", body)
        self.assertIn("target: google_apis", body)
        self.assertIn("arch: x86_64", body)
        self.assertIn("ci/emulator-display-profile.sh", body)
        self.assertIn("ci/release-emulator-e2e.sh", body)
        self.assertIn("software AVC encoder", body)

    def test_the_script_runs_the_capture_gate_with_the_supplied_apk(self):
        script = EMULATOR_GATE_SCRIPT.read_text(encoding="utf-8")
        self.assertIn("--apk)", script)
        self.assertIn("--previous-apk)", script)
        self.assertIn("versionCode $CURRENT_CODE is not greater", script)
        self.assertIn("state=stopped", script)
        self.assertIn("ffprobe", script)
        self.assertIn("recording.mp4", script)

    def test_publication_waits_for_the_emulator(self):
        body = job_body("verify")
        self.assertIn("needs: [prepare, apk, emulator, assets]", body)
        self.assertIn("needs.emulator.result == 'success'", body)

    def test_the_docs_name_the_emulator_gate_and_its_limits(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("emulator", doc)
        self.assertIn("API 35", doc)
        self.assertIn("software AVC encoder", doc)
        self.assertIn("previous release", doc)


SBOM_SCRIPT = ROOT / "tools" / "sbom.py"


class ReleaseAssetTests(unittest.TestCase):
    """Every artifact, one checksum file and provenance (issue #69)."""

    def test_the_signed_bundles_are_kept_for_the_audit_window(self):
        body = job_body("maven-central")
        self.assertIn("name: maven-bundles", body)
        self.assertIn("out/*-bundle.zip", body)
        self.assertIn("retention-days: 90", body)

    def test_a_replay_that_builds_no_bundle_does_not_fail(self):
        body = job_body("maven-central")
        start = body.index("name: maven-bundles")
        chunk = body[start:body.index("- name:", start)]
        self.assertIn("if-no-files-found: warn", chunk,
                      "an already-published replay exits before building a bundle")

    def test_the_aars_and_client_distribution_are_kept(self):
        maven = job_body("maven-central")
        self.assertIn("name: maven-artifacts", maven)
        self.assertIn("android-control-surface/build/m2repo", maven)
        self.assertIn("path: release-assets/", maven)
        pypi = job_body("pypi")
        self.assertIn("name: client-dist", pypi)
        self.assertIn("dist/*", pypi)

    def test_the_maven_artifact_upload_is_flat(self):
        body = job_body("maven-central")
        self.assertIn("release-assets", body)
        self.assertNotIn("path: |\n            build/m2repo", body)
        self.assertIn('for suffix in .aar .pom .module -sources.jar -javadoc.jar',
                      body)
        self.assertIn("expected 10 release files", body)

    def test_a_backfill_fetches_published_files_that_were_not_rebuilt(self):
        body = job_body("maven-central")
        self.assertIn("already-published", body)
        self.assertIn("fetching $name from Central", body)
        self.assertIn("https://repo1.maven.org/maven2/io/github/mbanucu", body)

    def test_the_assets_job_attaches_both_aars_the_client_and_the_sbom(self):
        body = job_body("assets")
        self.assertIn("name: maven-artifacts", body)
        self.assertIn("name: client-dist", body)
        self.assertIn('gh release download "$TAG"', body)
        self.assertIn("tools/sbom.py", body)
        self.assertIn('gh release upload "$TAG" "${files[@]}" --clobber', body)
        self.assertIn('screenstream-$VERSION-checksums.txt', body)

    def test_the_assets_job_rejects_restored_subdirectories(self):
        body = job_body("assets")
        flat = body.index("The downloaded assets are flat")
        sbom = body.index("tools/sbom.py")
        attest = body.index("actions/attest-build-provenance@v4")
        upload = body.index('gh release upload "$TAG" "${files[@]}" --clobber')
        self.assertLess(flat, sbom)
        self.assertLess(flat, attest)
        self.assertLess(flat, upload)
        self.assertIn("find assets -maxdepth 1 -type f", body)
        self.assertNotIn('gh release upload "$TAG" assets/*', body)

    def test_provenance_is_attested_for_the_apk_aars_and_wheel(self):
        body = job_body("assets")
        self.assertIn("actions/attest-build-provenance@v4", body)
        self.assertIn("id-token: write", body)
        self.assertIn("attestations: write", body)
        for pattern in (".apk", "screenstream-${{ needs.prepare.outputs.version }}.aar",
                        "android-control-surface-${{ needs.prepare.outputs.version }}.aar",
                        "screenstream_client-*.whl"):
            self.assertIn(pattern, body)

    def test_verify_checks_one_checksum_file_for_every_asset(self):
        body = step_body("Every attached asset matches the combined checksum")
        self.assertIn('gh release download "$tag"', body)
        self.assertIn('sha256sum -c "screenstream-$version-checksums.txt"', body)

    def test_the_sbom_lists_each_file_with_its_sha256(self):
        with tempfile.TemporaryDirectory() as directory:
            files = []
            for name in ("screenstream-9.9.9.apk", "screenstream-9.9.9.aar",
                         "screenstream_client-9.9.9-py3-none-any.whl"):
                path = Path(directory) / name
                path.write_bytes(name.encode())
                files.append(str(path))
            output = Path(directory) / "sbom.json"
            done = subprocess.run(
                [sys.executable, str(SBOM_SCRIPT), "9.9.9", str(output), *files],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(0, done.returncode, done.stderr)
            bom = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual("CycloneDX", bom["bomFormat"])
        self.assertEqual(3, len(bom["components"]))
        purls = {component["purl"] for component in bom["components"]}
        self.assertTrue(any(purl.startswith("pkg:maven/") for purl in purls))
        self.assertTrue(any(purl.startswith("pkg:pypi/") for purl in purls))
        for component in bom["components"]:
            self.assertEqual("SHA-256", component["hashes"][0]["alg"])

    def test_the_docs_list_the_assets_and_provenance(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("assets", doc)
        self.assertIn("SBOM", doc)
        self.assertIn("attestation", doc)
        self.assertIn("checksum", doc)


class VerifyOnlyDispatchTests(unittest.TestCase):
    """target=verify exercises every gate and uploads nothing (issue #70)."""

    def test_the_dispatch_offers_a_verify_target_without_a_tag(self):
        text = workflow()
        self.assertIn("          - verify\n", text)
        self.assertIn("(empty for target=verify)", text)
        self.assertIn("required: false", text)
        self.assertNotIn("        description: 'Existing tag to backfill, for example v0.3.0'\n        required: true", text)

    def test_verify_builds_both_libraries_the_apk_and_the_client(self):
        body = job_body("verify-only")
        self.assertIn(":assembleRelease :android-control-surface:assembleRelease", body)
        self.assertIn("python3 -m build client", body)
        self.assertIn("screenstream-$VERSION.apk", body)
        self.assertIn("screenstream-stream screenstream-fmp4 screenstream-ui", body)

    def test_verify_runs_the_signer_provider_and_emulator_gates(self):
        body = job_body("verify-only")
        self.assertIn("apksigner verify --print-certs", body)
        self.assertIn("release/keystore.sha256", body)
        self.assertIn("aapt2 dump badging", body)
        self.assertIn("aapt2 dump xmltree", body)
        self.assertIn("ControlProvider", body)
        self.assertIn("reactivecircus/android-emulator-runner@v2", body)
        self.assertIn("ci/release-emulator-e2e.sh", body)

    def test_verify_also_updates_over_the_previous_release(self):
        body = job_body("verify-only")
        self.assertIn("gh release list --exclude-drafts", body)
        self.assertIn("PREVIOUS_APK", body)
        self.assertIn('[ "$tag" = "v$VERSION" ] && continue', body)

    def test_verify_uploads_nothing_anywhere(self):
        body = job_body("verify-only")
        for command in ("gh release create", "gh release upload", "gh release edit",
                        "gh release delete", "publish.sh", "gh-action-pypi-publish",
                        "upload-artifact"):
            self.assertNotIn(command, body)
        # Reading a published release to test the update path is not an upload.
        self.assertIn("gh release download", body)
        self.assertIn("gh release list", body)
        self.assertIn("nothing uploaded", body)

    def test_a_verify_dispatch_does_not_open_a_draft(self):
        prepare = job_body("prepare")
        self.assertIn("inputs.target == 'verify' && github.sha", prepare)
        draft = step_body("Create the release as a draft")
        self.assertIn("if: ${{ inputs.target != 'verify' }}", draft)
        resolved = step_body("Resolve the tag")
        self.assertIn('if [ "$TARGET" = "verify" ]', resolved)
        self.assertIn('tag=""', resolved)
        self.assertIn("nothing is uploaded or published", resolved)

    def test_publication_jobs_skip_a_verify_dispatch(self):
        text = workflow()
        for job in ("maven-central", "pypi", "apk", "assets", "publish-release"):
            body = job_body(job)
            self.assertIn("github.event_name == 'push'", body,
                          "%s must only run for a tag push or a backfill" % job)
        self.assertIn("inputs.target == 'verify'", job_body("verify-only"))

    def test_a_prerelease_flag_stops_before_publishing(self):
        body = job_body("prepare")
        self.assertIn("--json isPrerelease", body)
        self.assertIn("marked prerelease", body)
        self.assertIn("publishes stable versions only", body)
        text = workflow()
        self.assertLess(text.index("--json isPrerelease"), text.index("  maven-central:\n"))

    def test_the_runbook_covers_every_stage_and_the_registry_limits(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "## When a stage fails",
            "Resume a Maven-only failure",
            "Resume a PyPI-only failure",
            "Remove a draft and abandon a version",
            "Yank on PyPI, nothing on Central",
            "Mark a release broken",
            "Maven Central is immutable",
            "gh release delete v0.4.0 --yes",
            "screenstream-client==0.4.0",
            "target=verify",
            "### Prereleases",
            "is marked prerelease",
        ):
            self.assertIn(phrase, doc)

    def test_the_runbook_is_reachable_from_the_failure_message(self):
        prepare = job_body("prepare")
        self.assertIn("docs/release.md#when-a-stage-fails", prepare)

    def test_the_docs_define_the_prerelease_policy(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("A stable version must never reach Central or PyPI", doc)
        self.assertIn("v0.4.0-rc1", doc)
        self.assertIn("no path through this pipeline", doc)


class FinishDispatchTests(unittest.TestCase):
    """A failure after the uploads must be resumable without repeating them.

    0.4.0 failed in ``verify`` with ``failed to run git: fatal: not a git
    repository`` because that job had no checkout, and there was no dispatch
    that could re-verify an existing draft: ``target=all`` would have hit PyPI
    with the files it already had.
    """

    def test_the_dispatch_offers_a_finish_target(self):
        self.assertRegex(workflow(), r"(?m)^          - finish$",
                         "target=finish is the resume path")

    def test_verify_checks_out_the_tree_it_verifies(self):
        job = job_body("verify")
        checkout = job.index("uses: actions/checkout@v7")
        first_step = job.index("- name: The draft has the expected assets")
        self.assertLess(checkout, first_step,
                        "verify reads release/keystore.sha256 and tools/versions.py "
                        "and its gh calls need a repository")

    def test_finish_runs_verify_and_publish(self):
        self.assertIn("inputs.target == 'finish'", job_body("verify").split("steps:")[0])
        publish = job_body("publish-release").split("steps:")[0]
        self.assertIn("inputs.target == 'finish'", publish)

    def test_finish_uploads_nothing(self):
        for job in ("maven-central", "pypi", "apk", "emulator", "assets"):
            header = job_body(job).split("steps:")[0]
            self.assertNotIn("finish", header,
                             "%s must not run for target=finish" % job)

    def test_a_pypi_retry_skips_the_files_it_already_has(self):
        body = step_body("Upload to PyPI")
        self.assertIn("skip-existing: true", body)

    def test_every_job_that_names_a_repository_can_find_one(self):
        """`gh` infers the repo from git, so a job with a gh call needs a tree.

        verify and publish-release both failed with
        ``failed to run git: fatal: not a git repository`` in the v0.4.0 run,
        one after the other. Check every job, not just the two that broke.
        """
        text = workflow()
        parts = re.split(r"(?m)^  ([a-z][a-z-]*):\n", text)
        missing = []
        for index in range(1, len(parts), 2):
            name, body = parts[index], parts[index + 1]
            calls = re.findall(r"\bgh (?:release|run|api|workflow)\b[^\n]*", body)
            if not calls:
                continue
            if "actions/checkout" in body:
                continue
            bare = [call for call in calls
                    if "-R " not in call and "--repo" not in call]
            if bare:
                missing.append(name)
        self.assertEqual([], missing,
                         "these jobs call gh without a checkout or -R: %s"
                         % ", ".join(missing))

    def test_the_runbook_names_the_resume_path(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("Resume a late failure", doc)
        self.assertIn("target=finish", doc)


PUBLISH_SCRIPT = ROOT / "publish.sh"


def publish_script():
    return PUBLISH_SCRIPT.read_text(encoding="utf-8")


class MavenWaitBudgetTests(unittest.TestCase):
    """A slow Central day must not fail a release that is publishing (#92).

    The 0.4.0 release waited 443.8 s and 566.1 s for ``PUBLISHED`` against a
    900 s budget, and spent 15.3 s in each ``VALIDATING`` phase because a state
    change cost up to one 15 s poll. These are text checks on ``publish.sh``;
    nothing here talks to the portal.
    """

    def test_the_budget_is_twice_the_worst_wait_observed(self):
        script = publish_script()
        self.assertIn("wait_for=${WAIT_TIMEOUT:-1800}", script)
        self.assertNotIn("wait_for=${WAIT_TIMEOUT:-900}", script)
        self.assertIn("twice the worst wait", script,
                      "the budget's comment must say why 1800 s was chosen")
        self.assertIn("566.1", script,
                      "the comment must name the worst wait it is twice")
        budget = script.index("wait_for=${WAIT_TIMEOUT:-1800}")
        comment = script[script.rindex("\n\n", 0, budget):budget]
        self.assertIn("Central", comment,
                      "the comment must say Central's sync is the slow part")

    def test_the_poll_interval_is_five_seconds(self):
        script = publish_script()
        self.assertIn("delay=${WAIT_INTERVAL:-5}", script)
        self.assertNotIn("delay=${WAIT_INTERVAL:-15}", script)
        self.assertIn("WAIT_INTERVAL      seconds between --wait polls (default 5)",
                      script)
        self.assertIn("WAIT_TIMEOUT       seconds --wait gives the portal (default 1800)",
                      script)

    def test_a_timeout_says_the_deployment_may_still_be_publishing(self):
        script = publish_script()
        start = script.index('if [ $((SECONDS - started)) -ge "$wait_for" ]')
        block = script[start:script.index("\n        fi", start)]
        self.assertIn("is still $state", block, "the message must name the state")
        self.assertIn("$((SECONDS - started))", block,
                      "the message must name the elapsed time")
        self.assertIn("may still be publishing", block)
        self.assertIn("not a failed release", block)
        self.assertIn("--status $id", block)
        self.assertNotIn("FAILED", block,
                         "a timeout must not read like the FAILED state")

    def test_failed_and_published_still_end_the_wait(self):
        script = publish_script()
        self.assertIn("deployment $id FAILED validation; nothing was published",
                      script)
        self.assertIn("deployment $id is PUBLISHED", script)

    def test_the_runbook_names_the_budget_and_the_status_check(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("1800", doc)
        self.assertIn("566.1", doc)
        self.assertIn("--status <id>", doc)
        self.assertIn("not a failed release", doc)


GRADLE_JOBS = ("verify-only", "maven-central")


class ParallelMavenWaitTests(unittest.TestCase):
    """Both deployments are released and watched in one wait (issue #93).

    0.4.0 spent 443.8 s waiting for the control surface and then 566.1 s waiting
    for screenstream. Central syncs the two independent deployments in parallel
    on its side, so one loop over both ids costs the slower one, about 7½
    minutes less per release. These are text checks on ``publish.sh``, the
    workflow and the runbook; nothing here talks to the portal.
    """

    def test_wait_accepts_one_or_more_ids(self):
        script = publish_script()
        self.assertIn("bash publish.sh --wait <id>...", script)
        self.assertIn("bash $0 --wait <id> [<id>...]", script)
        self.assertIn('shift\n        ids=("$@")', script)
        self.assertIn("count=${#ids[@]}", script)
        self.assertNotIn("declare -A", script,
                         "macOS bash 3.2 and Termux have no associative arrays")

    def test_the_loop_reads_and_releases_every_id(self):
        script = publish_script()
        loop = script[script.index("count=${#ids[@]}"):]
        self.assertIn('while [ "$index" -lt "$count" ]', loop)
        self.assertIn("id=${ids[$index]}", loop)
        self.assertIn('status "$id"', loop)
        self.assertIn('release "$id"', loop)
        self.assertIn('[ "$state" = PUBLISHED ] || remaining=', loop)
        self.assertIn('if [ "$remaining" -eq 0 ]', loop)

    def test_a_failed_or_timed_out_deployment_names_itself(self):
        script = publish_script()
        self.assertIn(
            "deployment $id FAILED validation; nothing was published: $name",
            script, "a failure on either deployment must name id and artifact")
        start = script.index('if [ $((SECONDS - started)) -ge "$wait_for" ]')
        block = script[start:script.index("\n        fi", start)]
        self.assertIn("is still $state", block)
        self.assertIn("--status $id", block)
        self.assertIn("may still be publishing", block)
        self.assertIn("not a failed release", block)
        self.assertNotIn("FAILED", block)

    def test_published_reports_its_own_elapsed_time(self):
        script = publish_script()
        self.assertIn(
            'echo "deployment $id is PUBLISHED after '
            '$((SECONDS - started))s ($name)"', script)
        self.assertIn('if [ "$previous" != PUBLISHED ]', script,
                      "a re-run must print the line once, not on every poll")

    def test_the_workflow_uploads_both_and_then_waits_once(self):
        body = step_body(PUBLISH_STEP)
        dependency = body.index(
            "ARTIFACT=android-control-surface bash publish.sh --upload")
        root = body.index("ARTIFACT=screenstream bash publish.sh --upload")
        wait = body.index("bash publish.sh --wait")
        self.assertLess(dependency, wait)
        self.assertLess(root, wait)
        self.assertNotIn("--wait", body[dependency:root],
                         "no wait between the two uploads")
        self.assertEqual(1, body.count("bash publish.sh --wait"),
                         "one wait loop covers both deployments")

    def test_the_summary_shows_both_waits_and_the_total(self):
        body = step_body(PUBLISH_STEP)
        self.assertIn('tee -a "$GITHUB_STEP_SUMMARY"', body,
                      "the per-deployment PUBLISHED lines go on the summary")
        self.assertIn("total=$((SECONDS - started))", body)
        self.assertIn("total wait:", body)
        self.assertIn("${total}s", body)
        # Both ids are named before the wait, so each teed per-id line maps back
        # to an artifact.
        self.assertIn("deployment \\`$control\\`", body)
        self.assertIn("deployment \\`$screen\\`", body)

    def test_the_runbook_names_the_window_and_why_it_is_accepted(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        for phrase in (
            "### The Maven dependency window",
            "For the shorter of the two waits",
            "about 7 minutes",
            "retries a 404 for five minutes",
            "one release transaction",
            "cost 7½ minutes on every release",
            "names the deployment id and artifact",
        ):
            self.assertIn(phrase, doc, phrase)


class GradleDependencyCacheTests(unittest.TestCase):
    """A cold Gradle resolve must not spend a release attempt (#95).

    0.4.0's first ``publish to Maven Central`` attempt died with ``Received
    status code 429`` while resolving AGP 9.5.2's tree on a fresh runner, and a
    rerun passed. These are text checks on the workflow and ``publish.sh``: no
    YAML parser, no Gradle, no network.
    """

    def test_every_job_that_runs_gradle_sets_up_its_cache(self):
        for job in GRADLE_JOBS:
            self.assertIn("gradle/actions/setup-gradle@v5.0.2", job_body(job),
                          "%s resolves the AGP tree and needs a warm cache" % job)
        for job in ("apk", "pypi", "emulator", "assets", "verify"):
            self.assertNotIn("gradle/actions/setup-gradle", job_body(job),
                             "%s does not run Gradle; build.sh is plain javac" % job)

    def test_a_tag_run_only_reads_the_cache(self):
        for job in GRADLE_JOBS:
            self.assertIn("cache-read-only: ${{ github.ref_type == 'tag' }}",
                          job_body(job))

    def test_the_setup_precedes_the_gradle_invocation(self):
        verify_only = job_body("verify-only")
        self.assertLess(verify_only.index("gradle/actions/setup-gradle@v5.0.2"),
                        verify_only.index("./gradlew"))
        maven = job_body("maven-central")
        self.assertLess(maven.index("gradle/actions/setup-gradle@v5.0.2"),
                        maven.index("name: Publish"))

    def test_the_gradle_resolve_retries_429_and_503_and_nothing_else(self):
        script = publish_script()
        start = script.index("gradle_log=$out/gradle-$artifact_id.log")
        block = script[start:script.index('\n    cat "$gradle_log"', start)]
        self.assertIn("attempt=1", block)
        self.assertIn('[ "$attempt" -ge 3 ]', block, "the retry must be bounded")
        self.assertIn("grep -oE 'status code (429|503)'", block,
                      "only a repository limit is retried")
        self.assertIn("backoff=10", block)
        self.assertIn("backoff=30", block)
        self.assertIn("exit 1", block, "any other failure is re-raised")
        # Only the Gradle invocation is retried; the portal upload is not.
        self.assertIn('bash "$here/gradlew"', block)
        self.assertNotIn("publisher/upload", block)
        self.assertNotIn("--upload", block)

    def test_the_resolve_log_is_printed_before_the_publish_phases(self):
        script = publish_script()
        gradle = script.index("== $artifact_id $version: gradle ==")
        signing = script.index("== $artifact_id $version: signing")
        uploading = script.index("== $artifact_id $version: uploading ==")
        self.assertLess(gradle, signing)
        self.assertLess(signing, uploading)
        self.assertLess(script.index('cat "$gradle_log"'), signing,
                        "the resolve output must be visible before the publish")

    def test_the_runbook_says_a_registry_limit_is_not_a_release_attempt(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("gradle/actions/setup-gradle", doc)
        self.assertIn("429", doc)
        self.assertIn("release attempt", doc)


class ParallelApkChainTests(unittest.TestCase):
    """The APK chain starts with prepare, not after the registries (#94).

    Maven's publish waits ~18 minutes on Central; the APK build and the 30-minute
    emulator gate spent that time idle behind it. Nothing in either job reads a
    registry outcome, so both belong beside the registries, and the draft keeps
    the early asset invisible. These are text checks on the workflow and the
    runbook; no YAML parser, no workflow run.
    """

    def header(self, name):
        return job_body(name).split("steps:")[0]

    def test_the_apk_needs_only_prepare(self):
        apk = self.header("apk")
        self.assertIn("needs: [prepare]\n", apk)
        for registry in ("maven-central", "pypi"):
            self.assertNotIn(registry, apk,
                             "apk must not wait for or read %s" % registry)

    def test_the_emulator_still_follows_the_apk(self):
        emulator = self.header("emulator")
        self.assertIn("needs: [prepare, apk]", emulator)
        self.assertNotIn("maven-central", emulator)
        self.assertNotIn("pypi", emulator)

    def test_assets_waits_for_the_registries_and_the_apk(self):
        self.assertIn("needs: [prepare, maven-central, pypi, apk]",
                      self.header("assets"))

    def test_publication_still_waits_for_everything(self):
        self.assertIn("needs: [prepare, apk, emulator, assets]",
                      self.header("verify"))
        self.assertIn("needs.emulator.result == 'success'",
                      self.header("verify"))
        self.assertIn("needs: [prepare, verify]", self.header("publish-release"))

    def test_the_dispatch_targets_still_select_the_apk(self):
        apk = self.header("apk")
        self.assertIn("inputs.target == 'all'", apk)
        self.assertIn("inputs.target == 'apk'", apk)
        self.assertIn("github.event_name == 'push'", apk)
        self.assertNotIn("finish", apk)

    def test_the_docs_describe_the_parallel_apk_chain(self):
        doc = " ".join(RELEASE_DOC.read_text(encoding="utf-8").split())
        self.assertIn("two branches that run at once", doc)
        self.assertIn("APK chain beside the registries", doc)
        self.assertIn("prepare, maven-central, pypi and apk", doc)
        self.assertIn("invisible to users", doc)
        self.assertIn("still `PUBLISHING`", doc)


if __name__ == "__main__":
    unittest.main()
