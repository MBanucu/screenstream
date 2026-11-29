#!/usr/bin/env bash
# Protects release tags: a v* ref can never be moved or deleted.
#
# A version number is permanent on Maven Central and PyPI, so a tag that can be
# moved afterwards would point a published version at a different commit. This
# creates the repository ruleset that blocks updates and deletions of
# refs/tags/v* with no bypass actors.
#
#   bash tools/protect-tags.sh
#   REPO=MBanucu/screenstream bash tools/protect-tags.sh
#
# It is idempotent: an existing ruleset with the same name is reported and left
# alone. Creating a ruleset needs repository admin; without it the API returns
# 403 and this script fails, which is the manual step recorded in
# docs/release.md. It never touches refs/heads/main (#22 owns that).
set -euo pipefail

repo=${REPO:-$(gh repo view --json nameWithOwner --jq .nameWithOwner)}
name="protect release tags"

existing=$(gh api "repos/$repo/rulesets" \
    --jq ".[] | select(.name == \"$name\") | .id" 2>/dev/null || true)
if [ -n "$existing" ]; then
    echo "$repo already has ruleset '$name' (id $existing)"
    exit 0
fi

gh api -X POST "repos/$repo/rulesets" --input - <<'JSON'
{
  "name": "protect release tags",
  "target": "tag",
  "enforcement": "active",
  "conditions": {
    "ref_name": {
      "include": ["refs/tags/v*"],
      "exclude": []
    }
  },
  "rules": [
    {"type": "update"},
    {"type": "deletion"}
  ],
  "bypass_actors": []
}
JSON

echo "created '$name' on $repo: refs/tags/v* can no longer be moved or deleted"
