#!/usr/bin/env python3
"""The docs index, checked against the pages it routes.

``docs/README.md`` is the index the per-surface split left behind: a table that
routes a surface to its directory, page and test command, and one sentence per
surface. This test keeps that table and the front page's *Where to go* table in
step with the files: every ``docs/*.md`` page is listed in both, and every
relative link and heading anchor in the README and the pages resolves.

It reads text and paths only — no phone, no Android and no network — so a page
added without its row, or a link left behind by a rename, fails in the host
suite before a reader finds it.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
INDEX = DOCS / "README.md"
README = ROOT / "README.md"

LINK = re.compile(r"\]\(([^)\s]+)\)")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*:")

PAGES = sorted(page for page in DOCS.glob("*.md") if page != INDEX)
SURFACES = ("client/", "android-control-surface/", "app/", "src/", "test/", "ci/")


def slug(heading):
    """GitHub's heading anchor, close enough for the links in this repository."""
    text = heading.strip().lower()
    text = re.sub(r"[^\w\s-]", "", text)
    return re.sub(r"\s", "-", text.strip())


def anchors(path):
    found = set()
    seen = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = HEADING.match(line)
        if not match:
            continue
        base = slug(match.group(2))
        count = seen.get(base, 0)
        found.add(base if count == 0 else "%s-%d" % (base, count))
        seen[base] = count + 1
    return found


def links(path):
    return LINK.findall(path.read_text(encoding="utf-8"))


class DocsIndexTests(unittest.TestCase):

    def test_every_page_is_in_the_index(self):
        index = INDEX.read_text(encoding="utf-8")
        for page in PAGES:
            with self.subTest(page=page.name):
                self.assertIn("](%s)" % page.name, index,
                              "docs/%s has no row in docs/README.md" % page.name)

    def test_the_index_links_only_to_pages_that_exist(self):
        for target in links(INDEX):
            if SCHEME.match(target) or target.startswith("#"):
                continue
            with self.subTest(link=target):
                resolved = (DOCS / target.split("#")[0]).resolve()
                self.assertTrue(resolved.exists(),
                                "%s does not resolve from docs/" % target)

    def test_the_front_page_routes_to_every_page(self):
        readme = README.read_text(encoding="utf-8")
        for page in PAGES:
            with self.subTest(page=page.name):
                self.assertIn("docs/%s" % page.name, readme,
                              "README.md does not link docs/%s" % page.name)

    def test_every_relative_link_and_anchor_resolves(self):
        for page in [README, *sorted(DOCS.glob("*.md"))]:
            with self.subTest(page=str(page.relative_to(ROOT))):
                for target in links(page):
                    if SCHEME.match(target):
                        continue
                    path_part, _, fragment = target.partition("#")
                    if path_part:
                        target_path = (page.parent / path_part).resolve()
                    else:
                        target_path = page
                    with self.subTest(link=target):
                        self.assertTrue(target_path.exists(),
                                        "%s does not resolve" % target)
                        if fragment:
                            self.assertIn(fragment, anchors(target_path),
                                          "#%s is not a heading in %s"
                                          % (fragment, target_path.name))

    def test_the_index_names_each_surface_directory_and_command(self):
        index = INDEX.read_text(encoding="utf-8")
        flat = " ".join(index.split())
        self.assertIn("| surface | directory | page | test command |", flat)
        for directory in SURFACES:
            with self.subTest(directory=directory):
                self.assertIn("`%s`" % directory, index)
        self.assertIn("python3 -m unittest discover -s test", flat)
        self.assertIn("ci/emulator-e2e.sh", flat)
        self.assertIn("gradle :android-control-surface:test", flat)

    def test_the_index_says_the_release_script_owns_the_versions(self):
        flat = " ".join(INDEX.read_text(encoding="utf-8").split())
        self.assertIn("tools/release.sh", flat)
        self.assertIn("test/test_release_versions.py", flat)
        self.assertNotIn("#68", flat)
        self.assertIn("install-line versions", flat.lower())


if __name__ == "__main__":
    unittest.main()
