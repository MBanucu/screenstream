#!/usr/bin/env bash
# Publishes a library to Maven Central, through the Central Portal's bundle
# upload. There is no Gradle or Maven here (see build.sh), and the portal does
# not need one: it accepts a zip laid out as a Maven repository, with signatures
# and checksums beside the artifacts.
#
#   bash publish.sh                     # build, sign, checksum, zip screenstream
#   ARTIFACT=android-control-surface bash publish.sh
#                                       # ... and the control-surface library
#   bash publish.sh --upload            # ... and upload it; prints "deployment: <id>",
#                                       # or "deployment: already-published"
#   bash publish.sh --status <id>       # how did deployment <id> go?
#   bash publish.sh --publish <id>      # release a validated, USER_MANAGED deployment
#   bash publish.sh --wait <id>...      # ... and block until every one is PUBLISHED
#   VERSION=0.2.0 PGP_KEY=0xABCD bash publish.sh
#   (VERSION defaults to gradle/libs.versions.toml's projectVersion.)
#
# The control surface is screenstream's dependency. A release uploads both and
# watches both in one --wait loop: screenstream's POM can name a control-surface
# version that Central does not resolve yet for up to the shorter wait, which the
# release runbook accepts (verify already retries the same CDN lag).
#
# Environment:
#   ARTIFACT           screenstream (default) or android-control-surface
#   PGP_KEY            key to sign with (default: gpg's default secret key)
#   PGP_PASSPHRASE     the key's passphrase, for a key that has one; without it
#                      gpg tries to ask, which no piped shell can answer
#   CENTRAL_USERNAME   portal user token username   \  for every action that
#   CENTRAL_PASSWORD   portal user token password   /  talks to the portal; if
#                      unset, they are read from ~/.m2/settings.xml, server
#                      id "central"
#   SETTINGS           a different settings.xml to read that server from
#   CENTRAL_REPO       published repository checked before an upload, so a re-run
#                      reports what is already out instead of failing on it
#   WAIT_TIMEOUT       seconds --wait gives the portal (default 1800)
#   WAIT_INTERVAL      seconds between --wait polls (default 5)
#   GRADLE_PUBLISH     take the artifacts from the Gradle build's repository layout
#                      instead of build.sh, which is the only route that includes
#                      the .module file
#
# What Central checks, and where it comes from:
#   .aar, .pom, -sources.jar, -javadoc.jar   build.sh (or Gradle with GRADLE_PUBLISH)
#   .asc for every file above                gpg; the public key must be on a
#                                            keyserver Central can reach
#   .md5 .sha1 .sha256 .sha512 for each      sha*sum, over the file and its .asc
#   a verified namespace                     one-time, in the portal, for
#                                            io.github.mbanucu
#
# A version number is permanent on Central: once published, 0.1.0 belongs to
# this content forever. Publishing a fix means a new version.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
version=${VERSION:-$(python3 "$here/tools/versions.py" projectVersion)}
group=io.github.mbanucu
artifact_id=${ARTIFACT:-screenstream}
case "$artifact_id" in
    screenstream) build_mode=library ;;
    android-control-surface) build_mode=control-surface ;;
    *) echo "ARTIFACT=$artifact_id is not screenstream or android-control-surface" >&2; exit 2 ;;
esac
portal=${PORTAL:-https://central.sonatype.com}
# Where a published version is readable without a token. A version is permanent,
# so this is also how a re-run knows there is nothing left to do.
central_repo=${CENTRAL_REPO:-https://repo1.maven.org/maven2}
out=$here/out
# The Gradle log is redirected into $out before Gradle runs, so the
# directory has to exist on a fresh checkout (out/ is gitignored).
mkdir -p "$out"
bundle=$out/$artifact_id-$version-bundle.zip
tree=$out/bundle
action=${1:-bundle}
settings=${SETTINGS:-$HOME/.m2/settings.xml}

# The token is a secret, and a secret on a command line is a secret in the shell
# history: read it from Maven's settings.xml, which is where a machine that runs
# `mvn deploy` keeps the same credential anyway.
read_credentials() {
    if [ -n "${CENTRAL_USERNAME:-}" ] && [ -n "${CENTRAL_PASSWORD:-}" ]; then
        echo "token: from the environment" >&2
        return 0
    fi
    [ -f "$settings" ] || return 1
    local pair
    pair=$(python3 - "$settings" <<'EOF'
import sys, xml.etree.ElementTree as ET
for server in ET.parse(sys.argv[1]).getroot().iter():
    if server.tag.split('}')[-1] != 'server':
        continue
    fields = {c.tag.split('}')[-1]: (c.text or '').strip() for c in server}
    if fields.get('id') == 'central' and fields.get('username') and fields.get('password'):
        print(fields['username'])
        print(fields['password'])
        break
EOF
)
    [ -n "$pair" ] || return 1
    CENTRAL_USERNAME=$(printf '%s\n' "$pair" | sed -n 1p)
    CENTRAL_PASSWORD=$(printf '%s\n' "$pair" | sed -n 2p)
    echo "token: $settings, server 'central'" >&2
}

if [ "$action" = --status ] || [ "$action" = --publish ] || [ "$action" = --wait ]; then
    if [ "$action" = --wait ]; then
        # One or more ids: a release watches both deployments in one loop, so it
        # costs the slower one instead of the sum of two waits (issue #93).
        shift
        ids=("$@")
        if [ "${#ids[@]}" -lt 1 ]; then
            echo "usage: bash $0 --wait <id> [<id>...]" >&2
            exit 2
        fi
    else
        id=${2:?deployment id}
    fi
    read_credentials || {
        echo "no token: set CENTRAL_USERNAME/CENTRAL_PASSWORD, or add a server" >&2
        echo "named 'central' to $settings" >&2
        exit 1
    }
    auth=$(printf '%s:%s' "$CENTRAL_USERNAME" "$CENTRAL_PASSWORD" | base64 | tr -d '\n')

    # A USER_MANAGED deployment that reached VALIDATED waits for exactly this:
    # a POST to the deployment itself. 204 means it is now PUBLISHING.
    release() {
        local target=$1
        curl --fail --silent --show-error -X POST -H "Authorization: Bearer $auth" \
            "$portal/api/v1/publisher/deployment/$target"
    }

    # /publisher/status answers 500 for deployments it has, so read the list:
    # the deployment's own GET is for the portal's UI, not for this question.
    # The program comes from -c, not stdin: stdin is the JSON being parsed.
    status() {
        local want=$1
        local listed
        listed=$(curl --fail --silent --show-error -H "Authorization: Bearer $auth" \
            "$portal/api/v1/publisher/deployments")
        printf '%s' "$listed" | python3 -c "
import json, sys
want = sys.argv[1]
data = json.load(sys.stdin)
items = data if isinstance(data, list) else data.get('deployments') or []
for item in items:
    if item.get('deploymentId') == want:
        print(json.dumps({k: item.get(k) for k in
                          ('deploymentName', 'deploymentState', 'createTimestamp')}))
        break
else:
    sys.exit('no deployment ' + want)
" "$want"
    }

    if [ "$action" = --publish ]; then
        release "$id"
        echo "deployment $id is publishing"
        exit 0
    fi
    if [ "$action" = --status ]; then
        status "$id"
        exit 0
    fi

    # --wait: a version is only usable once its deployment reads PUBLISHED, and a
    # re-run whose version already is PUBLISHED must report that instead of
    # spinning until the timeout. So every state has an answer: release a
    # VALIDATED deployment (the same POST --publish makes), keep polling the
    # transient ones, and stop on the two that are final. With more than one id
    # every id is polled each turn and the loop ends only when all are PUBLISHED,
    # so two uploads cost the slower deployment, not their sum (issue #93).
    # 1800 s is at least twice the worst wait ever observed: screenstream took
    # 566.1 s in the 0.4.0 release. Nearly all of that is Central syncing a
    # VALIDATED deployment to PUBLISHED, which is the slowest part of the portal
    # and not something this loop can hurry; a slower day must not fail a
    # release that is publishing correctly. A 5 s interval makes each state
    # change cost one poll instead of a fixed 15 s, while a whole wait is still
    # only a few dozen requests.
    count=${#ids[@]}
    # Parallel arrays rather than a map: this script also runs on macOS's bash
    # 3.2 and on Termux, where associative arrays are not available.
    states=()
    index=0
    while [ "$index" -lt "$count" ]; do
        states[$index]=UNKNOWN
        index=$((index + 1))
    done
    started=$SECONDS
    wait_for=${WAIT_TIMEOUT:-1800}
    delay=${WAIT_INTERVAL:-5}
    while :; do
        index=0
        remaining=0
        while [ "$index" -lt "$count" ]; do
            id=${ids[$index]}
            previous=${states[$index]}
            fields=$(status "$id" | python3 -c '
import json, sys
item = json.load(sys.stdin)
print((item.get("deploymentState") or "UNKNOWN"),
      (item.get("deploymentName") or "-"))
')
            state=${fields%% *}
            name=${fields#* }
            states[$index]=$state
            case "$state" in
                PUBLISHED)
                    if [ "$previous" != PUBLISHED ]; then
                        echo "deployment $id is PUBLISHED after $((SECONDS - started))s ($name)"
                    fi
                    ;;
                FAILED)
                    echo "deployment $id FAILED validation; nothing was published: $name" >&2
                    exit 1
                    ;;
                VALIDATED)
                    echo "deployment $id is VALIDATED; releasing it"
                    release "$id"
                    ;;
                *)
                    echo "deployment $id: $state"
                    ;;
            esac
            [ "$state" = PUBLISHED ] || remaining=$((remaining + 1))
            index=$((index + 1))
        done
        if [ "$remaining" -eq 0 ]; then
            exit 0
        fi
        if [ $((SECONDS - started)) -ge "$wait_for" ]; then
            index=0
            while [ "$index" -lt "$count" ]; do
                id=${ids[$index]}
                state=${states[$index]}
                if [ "$state" != PUBLISHED ]; then
                    echo "deployment $id is still $state after $((SECONDS - started))s" >&2
                    echo "check it with: bash $0 --status $id" >&2
                fi
                index=$((index + 1))
            done
            echo "it may still be publishing; this is not a failed release" >&2
            exit 1
        fi
        sleep "$delay"
    done
fi

# --- a version is permanent ----------------------------------------------------
# A re-run must not upload a bundle Central already has: the portal rejects the
# duplicate and the run fails on a release that is already live, which is the
# likely retry after the other half of a release failed.
#
# The portal's deployment list answers immediately and needs the token; the
# published repository answers without one but mirrors a publish minutes late.
# So ask the portal first and fall back to the repository, before spending a
# build either way.
if [ "$action" = --upload ]; then
    deployment_name=$artifact_id-$version
    existing_id=""
    existing_state=""
    if read_credentials >/dev/null 2>&1; then
        token=$(printf '%s:%s' "$CENTRAL_USERNAME" "$CENTRAL_PASSWORD" | base64 | tr -d '\n')
        found=$(curl --fail --silent --show-error \
            -H "Authorization: Bearer $token" \
            "$portal/api/v1/publisher/deployments" | python3 -c '
import json, sys
want = sys.argv[1]
data = json.load(sys.stdin)
items = data if isinstance(data, list) else data.get("deployments") or []
for item in items:
    if item.get("deploymentName") == want:
        print(item.get("deploymentId"), item.get("deploymentState"))
        break
' "$deployment_name" || true)
        existing_id=${found%% *}
        existing_state=${found#* }
    fi
    case "$existing_state" in
        PUBLISHED|PUBLISHING)
            echo "== $artifact_id $version: $existing_state as deployment $existing_id =="
            echo "deployment: already-published"
            exit 0
            ;;
        VALIDATED)
            # Uploaded and validated by an earlier run that never released it:
            # hand the deployment back so --wait can finish the job.
            echo "== $artifact_id $version: VALIDATED as deployment $existing_id, not uploading again =="
            echo "deployment: $existing_id"
            exit 0
            ;;
    esac
    if [ -z "$existing_state" ]; then
        code=$(curl --silent --output /dev/null --max-time 20 \
            --write-out '%{http_code}' \
            "$central_repo/${group//.//}/$artifact_id/$version/$artifact_id-$version.pom" || true)
        if [ "$code" = 200 ]; then
            echo "== $artifact_id $version: already published, nothing to upload =="
            echo "deployment: already-published"
            exit 0
        fi
    fi
fi

for tool in gpg md5sum sha1sum sha256sum sha512sum python3; do
    command -v "$tool" >/dev/null || { echo "missing $tool" >&2; exit 1; }
done

# --- the artifacts -------------------------------------------------------------
# build.sh writes five files per artifact. Gradle's repository layout writes six,
# the sixth being the .module a Gradle consumer reads instead of inferring the
# artifact from the POM's <packaging>. GRADLE_PUBLISH=1 takes the Gradle route,
# and publishing screenstream there also publishes its control-surface
# dependency into the same repository layout.
files_in=()
if [ -n "${GRADLE_PUBLISH:-}" ]; then
    echo "== $artifact_id $version: gradle =="
    tasks=(":android-control-surface:publishAllPublicationsToOutRepoRepository")
    if [ "$artifact_id" = screenstream ]; then
        tasks+=(":publishAllPublicationsToOutRepoRepository")
    fi
    # 0.4.0's first Maven job died resolving AGP 9.5.2's tree with a repository
    # 429, and a rerun of the same job passed. Retry only that and 503, at most
    # three attempts with 10 s then 30 s between them; any other failure is
    # raised on the first attempt. The retry wraps this Gradle invocation, never
    # the portal upload below.
    gradle_log=$out/gradle-$artifact_id.log
    attempt=1
    while :; do
        if bash "$here/gradlew" --no-daemon --console=plain \
                "${tasks[@]}" -Pversion="$version" >"$gradle_log" 2>&1; then
            break
        fi
        limit=$(grep -oE 'status code (429|503)' "$gradle_log" | head -n 1 || true)
        if [ -z "$limit" ] || [ "$attempt" -ge 3 ]; then
            cat "$gradle_log" >&2
            echo "$artifact_id $version: gradle failed${limit:+ on $limit} after $attempt attempt(s)" >&2
            exit 1
        fi
        if [ "$attempt" -eq 1 ]; then backoff=10; else backoff=30; fi
        echo "$artifact_id $version: gradle hit $limit; attempt $((attempt + 1)) of 3 in ${backoff}s"
        sleep "$backoff"
        attempt=$((attempt + 1))
    done
    # Printed before the signing and the upload so the log says whether the time
    # went to resolving the Gradle graph or to Central's own sync.
    cat "$gradle_log"
    src=$here/${artifact_id}/build/m2repo/${group//.//}/$artifact_id/$version
    if [ "$artifact_id" = screenstream ]; then
        src=$here/build/m2repo/${group//.//}/$artifact_id/$version
    fi
    for name in "$artifact_id-$version.pom" "$artifact_id-$version.aar" \
            "$artifact_id-$version.module" \
            "$artifact_id-$version-sources.jar" "$artifact_id-$version-javadoc.jar"; do
        files_in+=("$src/$name")
    done
else
    bash "$here/build.sh" "$build_mode"
    for name in "$artifact_id-$version.pom" "$artifact_id-$version.aar" \
            "$artifact_id-$version-sources.jar" "$artifact_id-$version-javadoc.jar"; do
        files_in+=("$out/$name")
    done
fi

# --- sign, checksum, lay out as a repository -----------------------------------
# Central's validation reads this tree; the zip's first entry is io/, not a
# wrapper directory.
rm -rf "$tree"
dir=$tree/${group//.//}/$artifact_id/$version
mkdir -p "$dir"

# A passphrase in the environment means signing can be non-interactive. Without
# one, gpg must be left free to ask pinentry, so --batch is not passed: in a
# terminal that works, in a pipe it fails loudly rather than signing with nothing.
sign=(--yes)
[ -n "${PGP_KEY:-}" ] && sign+=(-u "$PGP_KEY")
if [ -n "${PGP_PASSPHRASE:-}" ]; then
    sign+=(--batch --pinentry-mode loopback --passphrase-fd 3)
fi
created=0
for file in "${files_in[@]}"; do
    [ -f "$file" ] || { echo "missing artifact: $file" >&2; exit 1; }
    cp "$file" "$dir/$(basename "$file")"
    created=$((created + 1))
done

echo "== $artifact_id $version: signing $created files =="
for file in "$dir"/*; do
    gpg --armor --detach-sign "${sign[@]}" "$file" 3<<<"${PGP_PASSPHRASE:-}"
    # A signature nobody can verify is worse than none: check it here, while
    # the key is still in this machine's keyring.
    gpg --batch --verify "$file.asc" "$file" >/dev/null 2>&1 || {
        echo "the signature on $(basename "$file") does not verify" >&2
        exit 1
    }
done

echo "== $artifact_id $version: checksums =="
for file in "$dir"/*; do
    for algorithm in md5 sha1 sha256 sha512; do
        "${algorithm}sum" "$file" | cut -d' ' -f1 > "$file.$algorithm"
    done
done

python3 - "$tree" "$bundle" <<'EOF'
import os, sys, zipfile
root, bundle = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(bundle, 'w', zipfile.ZIP_DEFLATED) as z:
    for base, _, files in os.walk(root):
        for name in sorted(files):
            path = os.path.join(base, name)
            z.write(path, os.path.relpath(path, root))
EOF

count=$(ls -1 "$dir" | wc -l)
echo "built $bundle ($count files, $(wc -c < "$bundle") bytes)"

if [ "$action" != --upload ]; then
    cat <<EOF

To publish this:
  1. Namespace: io.github.mbanucu verified at $portal (once, in the browser;
     signing in with GitHub usually verifies it automatically).
  2. Signing key: the key's public half on a keyserver, or Central rejects the
     signatures:
         gpg --keyserver keyserver.ubuntu.com --send-keys \$(gpg --list-secret-keys --with-colons | awk -F: '/^sec/ {print \$5; exit}')
  3. Upload, with the user token from $portal → Account:
         CENTRAL_USERNAME=... CENTRAL_PASSWORD=... bash $0 --upload
     Or upload $bundle by hand on the portal's Publish page.
     To keep the token off the command line, put it in $settings:
         <server><id>central</id><username>…</username><password>…</password></server>
  Publishing is manual by default (\`publishingType\` USER_MANAGED): the upload
  validates, then waits for you to press Publish.
EOF
    exit 0
fi

read_credentials || {
    echo "no token: set CENTRAL_USERNAME/CENTRAL_PASSWORD, or add a server" >&2
    echo "named 'central' to $settings; see the steps above" >&2
    exit 1
}
auth=$(printf '%s:%s' "$CENTRAL_USERNAME" "$CENTRAL_PASSWORD" | base64 | tr -d '\n')
echo "== $artifact_id $version: uploading =="
response=$(curl --fail --silent --show-error \
    -H "Authorization: Bearer $auth" \
    -F "bundle=@$bundle;filename=$artifact_id-$version-bundle.zip" \
    "$portal/api/v1/publisher/upload?name=$artifact_id-$version&publishingType=USER_MANAGED")
echo "deployment: $response"
echo
echo "validation takes a few minutes; check it with:"
echo "  CENTRAL_USERNAME=... CENTRAL_PASSWORD=... bash $0 --status $response"
echo "then press Publish on $portal, or say --publishingType AUTOMATIC next time"
echo "to have a passing deployment publish itself."
