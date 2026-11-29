# Building and releasing

This page is for a maintainer: the two builds that produce the same libraries,
the APK release, and the order a release goes out in. Publishing to Maven
Central is detailed in [library.md](library.md), the PyPI half in
[client.md](client.md), and the on-device Gradle setup in
[termux-build.md](termux-build.md).

The [front page](../README.md) has the one-line build commands.

## Two builds

`build.sh` is the build this repository was written for: it needs no network and
no Gradle, and it is what made the published 0.1.0. `build.gradle.kts` is the same
library for Gradle, and it works on this phone too — Gradle 9.9.2 with AGP 9.5.2,
which is the AGP line that runs on Gradle 9.6+ (8.x dies on a Gradle internal API
that was removed there):

```bash
gradle :assembleRelease :android-control-surface:assembleRelease
gradle :android-control-surface:test   # device-free JVM tests for the surface
gradle checkBuildEnv             # JDK, SDK, compileSdk and aapt2, in one message
tools/termux-build.sh            # the same build, with the checks and caches
```

Versions and SDK levels live in `gradle/libs.versions.toml`; `build.sh`,
`publish.sh` and the CI workflows read the same file through
`tools/versions.py`, so AGP 9.5.2, compileSdk 35 and the project version are not
copied between scripts. The control surface is `:android-control-surface`, a
Gradle project and a separate AAR; screenstream depends on it, which is why the
root POM names it.

The two produce the same libraries, checked rather than assumed: for
screenstream and for the control surface, the Gradle AAR and the `build.sh` jar
expose the same `javap` API, with the manifests' permissions, activity and
service intact. The class bytes differ because the two invoke javac differently,
and the Gradle AARs carry `aar-metadata.properties` and no embedded dependency.

`build.sh` builds the control surface first, then screenstream against it, and
writes both sets of artifacts:

```bash
bash build.sh                 # out/screenstream-* and out/android-control-surface-*
bash build.sh control-surface # only the AAR/friends, for a consumer's prototype
bash build.sh apk             # both source trees in the app's dex
```

`./gradlew` is checked in, so a machine with nothing but a JDK can build it: the
wrapper downloads Gradle 9.9.2 itself, and `distributionSha256Sum` in
`gradle-wrapper.properties` pins the archive. CI validates the wrapper JAR as
well. There is also CI — `.github/workflows/ci.yml` runs the host-side tests
(control, wire format and fMP4) and the device-free control-surface JVM tests,
installs the client and checks both console scripts, builds both ways on ubuntu
and then fails if either artifact exposes a different API between the two builds
(compared with `javap`, not by trusting that they compile). It has an opt-in
self-hosted Termux job (repository variable `TERMUX_RUNNER=true`) and
`tools/termux-build.sh` for the phone itself. `.github/workflows/release.yml`
publishes a release. Its runs are serialized (`concurrency: release`,
`cancel-in-progress: false`) and every job has a `timeout-minutes`, so a dispatch
cannot race a `published` event into two uploads and a hung build cannot occupy a
runner for the six-hour default. Its Maven job runs `publish.sh` itself, once for
`android-control-surface` and then for `screenstream` (the dependency has to
exist first), rather than a second publishing path, with `GRADLE_PUBLISH=1` so
both bundles carry the Gradle `.module`, given the secrets
`SIGNING_KEY`, `MAVEN_CENTRAL_USERNAME` and `MAVEN_CENTRAL_PASSWORD`
(`SIGNING_PASSWORD` is optional and absent for the unprotected release key).
Those secrets live on the `maven` GitHub environment, so a run outside the
release ref cannot read them; the job refuses to build unless the imported key's
fingerprint matches
[`release/gpg-fingerprint`](../release/gpg-fingerprint)
(`2FDFEB31D3D8DE78F3411F97ED7C9674D046992C`), which is the key that signed the
published `0.3.0` artifacts. They
are configured in this repository, so a release run publishes instead of
stopping at the check. Its PyPI job publishes the client with trusted publishing,
described in [client.md](client.md).

What Gradle adds is what a publication wants rather than what a build needs:
module metadata (`.module`, which carries the variants a Gradle consumer selects
between — 0.1.0 has none, and 0.2.0 was published from this build to have it),
`publishToMavenLocal` for testing
a consumer, and a project an IDE or JitPack can open. It costs the first run about five minutes in
downloads; `build.sh` remains the path with no downloads at all. Two things it
needs on this device are already in place: `android.aapt2FromMavenOverride` in
`~/.gradle/gradle.properties` points AGP at Termux's own aapt2, and
`local.properties` (ignored by git) names the SDK. `local.properties.example` is
the template; [termux-build.md](termux-build.md) has the full setup, the measured
configuration/build-cache times and the upstream warnings that are deliberately
not ours.

## Releasing the app: the APK on GitHub

The app is not a Maven artifact, so its download is a GitHub release asset: the
workflow `.github/workflows/apk.yml` builds the APK for the tag being released,
signs it, and attaches it with a `sha256` beside it.

```bash
git tag -a v0.2.1 -m "screenstream 0.2.1"
git push origin v0.2.1
gh release create v0.2.1 --title "screenstream 0.2.1" --notes "..."   # the job follows
# or, for a release that already exists: gh workflow run apk -f tag=v0.2.1
```

**The signing key is the part that matters.** Android refuses to install an APK
signed with a different key over an installed app, so a release signed with a
debug key can never update the app it shipped: one key is generated once, kept
offline, and its keystore is in the repository's secrets. Three of them, in
settings → Secrets and variables → Actions:

| secret | what it is |
|---|---|
| `RELEASE_KEYSTORE_BASE64` | `base64 -w0 release.jks`, one line |
| `RELEASE_STORE_PASSWORD` | that keystore's password, and its key's |
| `RELEASE_KEY_ALIAS` | the key's alias, `screenstream` below |

```bash
keytool -genkeypair -keystore release.jks -storetype PKCS12 \
    -storepass "$STORE_PASSWORD" -keypass "$STORE_PASSWORD" \
    -alias screenstream -keyalg RSA -keysize 4096 -validity 10000 \
    -dname 'CN=screenstream,O=MBanucu,C=DE'
base64 -w0 release.jks > release.jks.b64
```

A PKCS12 keystore ties the key's password to the store's, which is why there is
one secret for both. Keep `release.jks` somewhere it survives this repository: a
lost key means no future release can update an install, only replace it.

`versionCode` is derived from the tag — `v0.2.1` becomes `201`
(`major*10000 + minor*100 + patch`) — because a package manager orders updates by
that integer, and the app had none. A tag that is not `major.minor.patch`, or
whose minor or patch is past 99, fails the job instead of inventing a code.

Before the APK is attached, the job also proves its identity: `apksigner verify
--print-certs` must print the certificate SHA-256 pinned in
[`release/keystore.sha256`](../release/keystore.sha256), `aapt2 dump badging`
must report the tag's `versionName` and the formula's `versionCode`, and that
code must be greater than every published release's. A wrong keystore secret, a
build that ignored `VERSION`, or a tag that would order as a downgrade fails
before anything is attached, even with `--clobber`.

Before the APK is attached, the job parses the built manifest with `aapt2` and
fails unless it declares the control provider at
`io.github.mbanucu.screenstream.control` with the `ControlProvider` class in its
dex. A tag cut from a commit that predates the control surface — v0.2.1 did —
therefore fails this gate instead of publishing an APK without it.

A local `bash build.sh apk` is unchanged and still signs with this machine's
debug key; `KEYSTORE`, `KEYSTORE_PASSWORD`, `KEY_ALIAS` and `VERSION_CODE` are
what the release job passes to sign with the real one. The first release-signed
APK cannot install over an install from `build.sh` — uninstall once, then updates
work.

### Rotating the signing key

The release certificate is pinned in `release/keystore.sha256`, and the workflow
refuses an APK signed by anything else. Rotation is therefore a deliberate
change, not an emergency override:

1. Generate the new keystore as above and replace the three `RELEASE_*`
   secrets.
2. Update `release/keystore.sha256` in the same pull request, with the rotation
   date and the reason in the commit message. The diff is the record of the old
   certificate.
3. **The old key can no longer update installs.** Android treats a different
   signer as a different app: every user must uninstall the old build once and
   install the new APK fresh. There is no in-place upgrade path. Say so in the
   release notes, and keep the old keystore archived (not in the repository) in
   case an old version must be inspected.

## Release checklist

One number, one tag, and Maven before PyPI. The client wheel carries all three
console scripts -- `screenstream-stream`, `screenstream-fmp4` and
`screenstream-ui` -- and, like the sdist, the GPL text from `client/LICENSE`; CI
checks that each script starts and the host-side tests check the licence is in
both archives:

1. **Bump the version** in `gradle/libs.versions.toml` (`projectVersion`) and in
   `client/pyproject.toml`. They must agree; `test/test_client.py` fails if they
   do not, and `release.yml` refuses a tag that matches neither.
2. **Tag the same number**: `git tag -a v<version>` and push the tag. The
   release workflow strips the leading `v`, so `v0.2.0` and `0.2.0` are the same
   version.
3. **The Maven job runs first**: `publish.sh` for `android-control-surface`, waits
   for `PUBLISHED`, then the same for `screenstream`, with `GRADLE_PUBLISH=1` so
   the bundle carries the Gradle `.module` beside the POM (six files per
   artifact). It needs the three required Maven secrets; without them the run
   stops at the check instead of uploading.
4. **Then PyPI**: the `pypi` job builds `client/` and uploads with trusted
   publishing. It waits for Maven on purpose, because a PyPI filename can never
   be replaced.
5. **The APK job follows the tag**: `apk.yml` signs with the release keystore and
   attaches `screenstream-<version>.apk` plus its `sha256`. It parses the built
   APK's manifest with `aapt2` before uploading: a tag whose APK has no control
   provider must fail.
6. **Re-running is safe**: an already-published Maven version prints
   `deployment: already-published` and uploads nothing, so retrying the PyPI half
   does not spend a version number.

Before the first release, the outside-the-repository setup is: the verified
`io.github.mbanucu` namespace, the signing key on a keyserver, the portal user
token, the PyPI trusted publisher and `pypi` environment, and the three APK
keystore secrets. [library.md](library.md) covers the first three,
[client.md](client.md) the PyPI two, and this page the keystore.

## See also

[README](../README.md) · [client](client.md) · [app](app.md) · [library](library.md) · [control surface](control-surface.md) · [release](release.md) · [Termux build](termux-build.md) · [limits](limits.md)
