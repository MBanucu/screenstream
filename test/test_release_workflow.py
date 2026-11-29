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


if __name__ == "__main__":
    unittest.main()
