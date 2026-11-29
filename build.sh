#!/usr/bin/env bash
# Builds screenstream and its control-surface library without Gradle: this
# repository was written on a phone whose toolchain has no aarch64 aapt2, so the
# build is the steps Gradle would take, scripted.
#
#   bash build.sh                    # both libraries: out/screenstream-<version>.* and
#                                    #                  out/android-control-surface-<version>.*
#   bash build.sh control-surface    # only the control-surface library
#   bash build.sh apk                # app: out/screenstream-app.apk, installable and driven by adb
#   VERSION=x.y.z bash build.sh
#
# The whole pipeline is third_party/termux-apkbuild, vendored verbatim and pinned
# by VERSION (see docs/termux-build.md). This file only holds what is specific to
# this repository: the version catalog, which artifact depends on which, and the
# app's three source roots. It used to carry its own copy of the aapt2/javac/d8/
# package/sign steps; that copy is gone.
#
# A library build writes, per artifact, the .aar, .jar, -sources.jar,
# -javadoc.jar and .pom. The control surface is a dependency of screenstream, so
# its artifact is built first and the screenstream POM names it.
#
# The APK is signed with the debug key unless a release key is given; a released
# APK has to be signed with the same key as the one it updates, so a release job
# passes all four of these and a local build passes none of them:
#
#   KEYSTORE           path to the keystore (default ~/.android/debug.keystore)
#   KEYSTORE_PASSWORD  its store password (default "android")
#   KEY_ALIAS          the key inside it (default androiddebugkey)
#   KEY_PASSWORD       that key's password (default "android")
#   VERSION_CODE       the integer a package manager orders releases by (default 1)
#
# The artifacts, and what each is for:
#
#   .aar          an Android app or test framework: classes.jar, the manifest, R.txt
#   .jar          a test framework that already has android.jar on its classpath
#   -sources.jar  a project that would rather read the sources than trust a binary
#   -javadoc.jar  required by Maven Central next to every artifact
#   .pom          the Maven descriptor; publish.sh signs and uploads it
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
apkbuild=$here/third_party/termux-apkbuild/bin/apkbuild
[ -x "$apkbuild" ] || {
    echo "missing $apkbuild; restore the vendored tool from third_party/termux-apkbuild/VERSION" >&2
    exit 1
}
"$apkbuild" version >/dev/null || exit 1

mode=${1:-library}
command -v python3 >/dev/null || { echo "missing python3" >&2; exit 1; }
# The version catalog is the one place these numbers live; tools/versions.py
# reads it without Gradle or Python 3.11's tomllib.
toml_value() { python3 "$here/tools/versions.py" "$1"; }
version=${VERSION:-$(toml_value projectVersion)}
version_code=${VERSION_CODE:-}
sources=$here/src/main/java
control_sources=$here/android-control-surface/src/main/java
control_manifest=$here/android-control-surface/AndroidManifest.xml
control_artifact=android-control-surface
screenstream_artifact=screenstream
api=$(toml_value compileSdk)
min_sdk=$(toml_value minSdk)
java=$(toml_value java)

case "$mode" in
    library|control-surface|apk) ;;
    *) echo "usage: bash build.sh [library|control-surface|apk]" >&2; exit 2 ;;
esac

out=$here/out
mkdir -p "$out"

# Both artifacts name this repository, not themselves: one repository, one SCM
# section in both POMs.
url=https://github.com/MBanucu/screenstream

build_control_surface() {
    "$apkbuild" aar \
        --manifest "$control_manifest" \
        --sources "$control_sources" \
        --out "$out" \
        --group io.github.mbanucu --artifact "$control_artifact" --version "$version" \
        --release "$java" --min-sdk "$min_sdk" \
        --pom --javadoc \
        --description "A uid-gated, token-capable ContentProvider control surface with a frozen key=value reply format." \
        --url "$url"
}

build_screenstream() {
    # The control surface's jar is on the compile classpath and d8's, the way a
    # Gradle library sees its api dependency; the POM says the same thing.
    "$apkbuild" aar \
        --manifest "$here/AndroidManifest.xml" \
        --sources "$sources" \
        --res "$here/src/main/res" \
        --classpath "$out/$control_artifact-$version.jar" \
        --dependency "io.github.mbanucu:$control_artifact:$version" \
        --no-r-class \
        --out "$out" \
        --group io.github.mbanucu --artifact "$screenstream_artifact" --version "$version" \
        --release "$java" --min-sdk "$min_sdk" \
        --pom --javadoc \
        --description "The phone's screen as raw RGBA frames on a local port, for apps and for tests." \
        --url "$url"
}

build_apk() {
    # The app is a manifest over the library. The control surface is compiled in
    # the same dex, the way a Gradle app's dex is its code plus its AARs.
    local -a sources_args=(--sources "$control_sources" --sources "$sources")
    if [ -d "$here/app/src" ]; then
        sources_args+=(--sources "$here/app/src")
    fi
    local -a version_args=(--version-name "$version")
    [ -n "$version_code" ] && version_args+=(--version-code "$version_code")
    "$apkbuild" apk \
        --manifest "$here/app/AndroidManifest.xml" \
        "${sources_args[@]}" \
        --res "$here/src/main/res" \
        "${version_args[@]}" \
        --out "$out/$screenstream_artifact-app.apk" \
        --release "$java" --min-sdk "$min_sdk" --target-sdk "$api"
}

case "$mode" in
    control-surface) build_control_surface ;;
    apk) build_apk ;;
    library) build_control_surface; build_screenstream ;;
esac
