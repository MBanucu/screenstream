#!/usr/bin/env bash
# The release pipeline's emulator gate: install the APK users download, update
# over the previous release, and run the same capture/MP4 assertions as the
# post-merge gate.
#
# The workflow downloads the draft asset and the previous release first and
# passes them as RELEASE_APK and (optionally) PREVIOUS_APK. The AVD is the
# emulator-e2e.yml one: API 35 google_apis x86_64 with a software AVC encoder
# and SwiftShader, so this proves the protocol, install and update paths, not a
# MediaTek encoder or the phone's panel.
#
# This is what reactivecircus/android-emulator-runner runs inside the booted
# AVD; it is also runnable by hand against an attached emulator:
#
#   RELEASE_APK=out/screenstream-0.4.0.apk PREVIOUS_APK=out/0.3.0.apk \
#       bash ci/release-emulator-e2e.sh
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
OUT="${EMULATOR_OUT:-$ROOT/out/emulator-release}"
export EMULATOR_OUT="$OUT"

: "${RELEASE_APK:?RELEASE_APK must name the downloaded release APK}"
args=(--apk "$RELEASE_APK")
if [ -n "${PREVIOUS_APK:-}" ]; then
    args+=(--previous-apk "$PREVIOUS_APK")
fi

bash "$ROOT/ci/emulator-e2e.sh" "${args[@]}"

{
    echo "### released APK emulator gate"
    echo "- x86_64 API 35 AVD, software AVC encoder (not the phone's encoder or panel)"
    grep -E 'install|update accepted|display|streaming|recording|ffprobe:' \
        "$OUT/run.log" 2>/dev/null | sed 's/^/- /' || true
    if [ -s "$OUT/ffprobe.txt" ]; then
        echo '```'
        cat "$OUT/ffprobe.txt"
        echo '```'
    fi
    echo "Artifacts: [emulator-release-${GITHUB_RUN_ID:-local}](${GITHUB_SERVER_URL:-https://github.com}/${GITHUB_REPOSITORY:-MBanucu/screenstream}/actions/runs/${GITHUB_RUN_ID:-local})"
} >>"${GITHUB_STEP_SUMMARY:-/dev/null}"
