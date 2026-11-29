#!/usr/bin/env bash
# One release, from a version number to an open draft.
#
#   tools/release.sh 0.4.0              # bump, test, build, commit on main, tag
#   tools/release.sh 0.4.0 --dry-run    # bump in place, print the plan, upload nothing
#   tools/release.sh 0.4.0 --branch     # bump on release/v0.4.0 and open a PR
#   tools/release.sh 0.4.0 --tag-only   # the bump PR merged: tag and open the draft
#
# The version is one number: gradle/libs.versions.toml, client/pyproject.toml,
# the README and the docs/library.md install examples. The host tests and both
# library builds run before anything is committed. On main the script waits for
# the ci and emulator-e2e runs of the bump commit, because release.yml refuses a
# tag whose commit has not passed them, then creates the annotated tag and pushes
# it. The tag starts the release transaction, which opens the draft and publishes
# it only after verify; this script replaces the draft's notes with generated
# notes plus the three artifact versions and prints the next step. It never
# publishes a release itself.
#
# RELEASE_ROOT is for the tests: it points the bump at a scratch tree instead of
# this checkout. It is not a supported release flag.
set -Eeuo pipefail

ROOT="${RELEASE_ROOT:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)}"
cd "$ROOT"

usage() {
    cat <<'EOF'
usage: tools/release.sh <major.minor.patch> [--dry-run | --branch | --tag-only]

  --dry-run  bump the files in place and print the plan; no tests, commit,
             tag, network call or release
  --branch   commit the bump on release/v<version>, push it and open a PR,
             then stop; tag after the PR is merged with --tag-only
  --tag-only the catalog and client already say <version> (the bump PR merged);
             skip the bump and builds, wait for CI, tag and open the draft
EOF
}

die() {
    echo "release: $*" >&2
    exit 1
}

version=""
dry_run=0
branch=0
tag_only=0
while [ $# -gt 0 ]; do
    case "$1" in
        --dry-run) dry_run=1 ;;
        --branch) branch=1 ;;
        --tag-only) tag_only=1 ;;
        -h|--help) usage; exit 0 ;;
        -*)
            usage >&2
            die "unknown option: $1"
            ;;
        *)
            [ -z "$version" ] || die "give one version, not '$version' and '$1'"
            version=$1
            ;;
    esac
    shift
done

[ -n "$version" ] || { usage >&2; exit 2; }
[ "$dry_run" -eq 0 ] || [ "$branch" -eq 0 ] \
    || die "--dry-run and --branch cannot be combined"
[ "$tag_only" -eq 0 ] || [ "$branch" -eq 0 ] \
    || die "--tag-only and --branch cannot be combined"
[ "$tag_only" -eq 0 ] || [ "$dry_run" -eq 0 ] \
    || die "--tag-only and --dry-run cannot be combined"
case "$version" in
    [0-9]*.[0-9]*.[0-9]*) ;;
    *) die "$version is not major.minor.patch" ;;
esac
case "$version" in
    *[!0-9.]*|*..*|.*|*.) die "$version is not major.minor.patch" ;;
esac
IFS=. read -r major minor patch extra <<<"$version"
[ -z "${extra:-}" ] || die "$version is not major.minor.patch"
for part in "$major" "$minor" "$patch"; do
    [ "$((10#$part))" -le 99 ] || die "$version: minor and patch must be 0-99 (versionCode is major*10000 + minor*100 + patch)"
done

current=$(sed -n 's/^projectVersion[[:space:]]*=[[:space:]]*"\([^"]*\)"/\1/p' \
    gradle/libs.versions.toml | head -n 1)
[ -n "$current" ] || die "gradle/libs.versions.toml has no projectVersion"
if [ "$tag_only" -eq 1 ]; then
    [ "$current" = "$version" ] \
        || die "--tag-only needs the catalog to already say $version, not $current"
else
    if [ "$current" = "$version" ]; then
        die "the catalog already says $version (use --tag-only if the bump is merged)"
    fi
    newest=$(printf '%s\n%s\n' "$current" "$version" | sort -V | tail -n 1)
    [ "$newest" = "$version" ] || die "$version is older than the catalog's $current"
fi
tag="v$version"

if [ "$dry_run" -eq 0 ]; then
    command -v git >/dev/null || die "git is required"
    command -v gh >/dev/null || die "gh is required (it opens and edits the draft)"
    [ -z "$(git status --porcelain)" ] || die "the working tree is not clean"
    [ "$(git branch --show-current)" = "main" ] || die "run this on main"
    git fetch --quiet origin main
    git merge-base --is-ancestor origin/main HEAD \
        || die "main is behind origin/main; fast-forward before releasing"
    if git rev-parse -q --verify "refs/tags/$tag" >/dev/null; then
        die "$tag already exists"
    fi
    if git ls-remote --exit-code --tags origin "refs/tags/$tag" >/dev/null 2>&1; then
        die "$tag already exists on origin"
    fi
    repo=$(gh repo view --json nameWithOwner --jq .nameWithOwner)
    if [ "$branch" -eq 0 ] && [ "$tag_only" -eq 0 ] \
            && gh api "repos/$repo/branches/main/protection" >/dev/null 2>&1; then
        die "main is protected; use --branch, merge the PR, then --tag-only"
    fi
fi

if [ "$tag_only" -eq 1 ]; then
    echo "== $version is already in the catalog: tagging without another bump"
else
echo "== $current -> $version: bumping the catalog, client and install examples"
python3 - "$version" <<'PY'
import re
import sys
from pathlib import Path

version = sys.argv[1]


def sub(path, pattern, replacement, *, count=0, expect=None):
    file = Path(path)
    text = file.read_text(encoding="utf-8")
    new, found = re.subn(pattern, replacement, text, count=count)
    if found == 0:
        sys.exit("%s: no text matched %r" % (path, pattern))
    if expect is not None and found != expect:
        sys.exit("%s: expected %d matches for %r, found %d"
                 % (path, expect, pattern, found))
    file.write_text(new, encoding="utf-8")


def coordinate(artifact, *, count=0, expect=None):
    sub("docs/library.md",
        r'(?<=implementation\("io\.github\.mbanucu:%s:)[^"]+' % artifact,
        version, count=count, expect=expect)


sub("gradle/libs.versions.toml",
    r'(?m)^(projectVersion\s*=\s*")[^"]+(")',
    lambda m: m.group(1) + version + m.group(2), count=1, expect=1)
sub("client/pyproject.toml",
    r'(?m)^(version\s*=\s*")[^"]+(")',
    lambda m: m.group(1) + version + m.group(2), count=1, expect=1)
sub("README.md",
    r'(?<=implementation\("io\.github\.mbanucu:screenstream:)[^"]+',
    version, count=1, expect=1)

# Only the install examples, not the historical paragraphs that say which
# version went out with which metadata.
coordinate("screenstream", count=1, expect=1)
coordinate("android-control-surface", count=1, expect=1)
sub("docs/library.md", r'(?<=out/screenstream-)[0-9]+\.[0-9]+\.[0-9]+',
    version, count=1, expect=1)
sub("docs/library.md", r'(?<=out/android-control-surface-)[0-9]+\.[0-9]+\.[0-9]+',
    version, count=1, expect=1)
sub("docs/library.md", r'(?<=libs/screenstream-)[0-9]+\.[0-9]+\.[0-9]+(?=\.aar)',
    version, count=1, expect=1)
PY
fi

if [ "$dry_run" -eq 1 ]; then
    echo "dry run: bumped $current -> $version in place"
    echo "dry run: would run the host tests, build.sh and both Gradle AARs"
    echo "dry run: would commit, tag $tag, push it and fill in the draft notes"
    if git rev-parse --git-dir >/dev/null 2>&1; then
        git diff --stat
    fi
    exit 0
fi

if [ "$tag_only" -eq 0 ]; then
    echo "== running the host tests"
    python3 -m unittest discover -s test

    echo "== building both libraries with build.sh"
    bash build.sh

    echo "== building both libraries with Gradle"
    ./gradlew --no-daemon --console=plain \
        :assembleRelease :android-control-surface:assembleRelease
fi

if [ "$branch" -eq 1 ]; then
    git switch -c "release/$tag"
    git add -A
    git commit -m "chore(release): $version"
    git push -u origin "release/$tag"
    gh pr create --title "chore(release): $version" --body \
        "Bump the catalog, client, README and docs/library.md to $version.

After merge, run \`tools/release.sh $version\` on main to tag it and open the draft." \
        --head "release/$tag"
    echo
    echo "PR opened. After it is merged, from main:"
    echo "  tools/release.sh $version --tag-only"
    exit 0
fi

# main is unprotected today, so the bump can be a direct commit. A protected
# main needs the pull-request path above; --tag-only then tags the merged bump.
if [ "$tag_only" -eq 0 ]; then
    git add -A
    git commit -m "chore(release): $version"
    echo "== pushing the bump commit"
    git push origin main
fi
sha=$(git rev-parse HEAD)

wait_for() {
    local workflow=$1 started=$SECONDS state status conclusion id
    while [ $((SECONDS - started)) -lt "${RELEASE_CI_TIMEOUT:-2700}" ]; do
        id=$(gh run list --workflow "$workflow" --commit "$sha" --limit 1 \
            --json databaseId --jq '.[0].databaseId // empty')
        if [ -n "$id" ]; then
            state=$(gh run view "$id" --json status,conclusion \
                --jq '[.status, (.conclusion // "")] | @tsv')
            status=${state%%$'\t'*}
            conclusion=${state#*$'\t'}
            if [ "$status" = "completed" ]; then
                [ "$conclusion" = "success" ] \
                    || die "$workflow on $sha finished $conclusion; fix it before tagging"
                echo "   $workflow: success"
                return 0
            fi
        fi
        sleep 15
    done
    die "$workflow did not finish for $sha within ${RELEASE_CI_TIMEOUT:-2700}s"
}

# release.yml refuses a tag whose commit has not passed both gates.
echo "== waiting for CI on $sha"
wait_for ci.yml
echo "== waiting for the emulator gate on $sha"
wait_for emulator-e2e.yml

echo "== tagging $tag"
git tag -a "$tag" -m "screenstream $version"
git push origin "$tag"

echo "== waiting for the release workflow to open the draft"
opened=0
for _ in $(seq 1 90); do
    if gh release view "$tag" --json isDraft --jq '.isDraft' 2>/dev/null \
            | grep -qx true; then
        opened=1
        break
    fi
    sleep 10
done
[ "$opened" -eq 1 ] || die "no draft appeared for $tag; check gh run list --workflow release.yml"

previous=$(git describe --tags --abbrev=0 --match 'v*' "$tag^" 2>/dev/null || true)
notes=$(mktemp)
trap 'rm -f "$notes"' EXIT
{
    echo "## screenstream $version"
    echo
    echo "| artifact | version |"
    echo "|---|---|"
    echo "| Android APK | \`$version\` |"
    echo "| screenstream AAR and android-control-surface | \`$version\` |"
    echo "| Python client | \`$version\` |"
    echo
} > "$notes"

api=(repos/"$repo"/releases/generate-notes
     -f "tag_name=$tag"
     -f "target_commitish=$sha")
[ -n "$previous" ] && api+=(-f "previous_tag_name=$previous")
if body=$(gh api "${api[@]}" --jq .body); then
    printf '%s\n' "$body" >> "$notes"
else
    echo "::warning::could not generate notes; the curated preamble is the draft body" >&2
fi

gh release edit "$tag" --notes-file "$notes"
echo
echo "Draft $tag is open with the three artifact versions and the merged PRs."
echo "The release workflow publishes it only after verify. Watch it with:"
echo "  gh run list --workflow release.yml --limit 1"
