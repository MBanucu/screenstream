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
owns a release transaction: a push of a `v*` tag creates the GitHub release as a
draft, publishes both registries, builds and attaches the APK beside them,
verifies the draft and only then publishes it. Its runs are serialized
(`concurrency: release`, `cancel-in-progress: false`) and every job has a `timeout-minutes`, so a dispatch
cannot race a tag push into two uploads and a hung build cannot occupy a
runner for the six-hour default. Its Maven job runs `publish.sh` itself for
`android-control-surface` and `screenstream`, uploads both, and then waits for
both deployments in one loop, rather than a second publishing path, with
`GRADLE_PUBLISH=1` so both bundles carry the Gradle `.module`, given the secrets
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

## One release transaction

There is one owner: `.github/workflows/release.yml`. It starts on a `v*` tag
push (or on `workflow_dispatch` for a backfill or a resume, or `target=verify`
for a no-upload dry run), and every stage is a job with a `needs:`. The GitHub
release is created **as a draft in the first job**, assets are attached while it
is a draft, and the last job flips it to published:

| job | what it does | what it leaves behind |
|---|---|---|
| `prepare` | checks the tag against the catalog and the client, opens the draft | a draft release, still unpublished |
| `verify-only` | `target=verify` dispatch: builds both libraries, the APK, client wheel/sdist, runs the signer/provider/client/emulator gates | nothing outside the runner |
| `maven-central` | `publish.sh` uploads both artifacts, then one wait watches both deployments | two permanent Central deployments |
| `pypi` | builds and uploads the client with trusted publishing | a wheel and sdist on PyPI |
| `apk` | builds, signs and identity-checks the APK, attaches it and its `sha256` to the draft | a draft asset |
| `emulator` | downloads that asset, installs it fresh and over the previous release, then runs the capture/frame/MP4 gate on the API 35 AVD | an install, update and playback proof |
| `assets` | collects both AARs with sources/javadoc, the client wheel and sdist, writes one checksum file and an SBOM, and attests build provenance | the complete release page |
| `verify` | reads everything back: Maven metadata/artifacts and the POM dependency, the PyPI client in a clean venv, and every attached asset against the combined checksum | a go/no-go for publication |
| `publish-release` | `gh release edit --draft=false` | the public release |

`target=finish` is the resume path for a release that is already fully
published to both registries and attached, but not yet public: it runs
`prepare`, `verify` and `publish-release` against the existing draft and
uploads nothing. The tag is the only input it needs.

On a tag push the graph has two branches that run at once:

```
prepare
├── maven-central → pypi
└── apk → emulator

assets           needs prepare, maven-central, pypi and apk
verify           needs prepare, apk, emulator and assets
publish-release  needs prepare and verify
```

The APK branch is the long pole, so it starts as soon as the draft exists
instead of after the registries; the emulator gate downloads the draft asset
and therefore starts while Maven is still `PUBLISHING`. The release is a
**draft**, so an early APK is invisible to users, and a registry failure still
leaves the release unpublished.

The ordering is deliberate, and it is the cross-stage policy:

- **Maven before PyPI.** A PyPI filename can never be replaced. If the AAR
  release fails, uploading the client would burn a version with nothing to
  install it against.
- **The APK chain beside the registries.** `apk` needs only `prepare`: it
  builds, signs and attaches the APK while `maven-central` and `pypi` publish,
  and nothing in it reads a registry outcome, environment or artifact. The
  `emulator` gate then needs only `apk`, so it runs beside both registries. A
  registry failure still leaves the draft unpublished; the APK on it is not
  user-visible, which is what a draft is for. `assets` waits for the registries
  and `apk`, so the complete page still only exists for a release whose
  libraries published.
- **The released APK before publication.** The `emulator` job downloads the
  draft asset, checks its `sha256`, installs it fresh, installs the previous
  published release and then this one over it (same signer, higher
  `versionCode`), and runs `content call status`, a headless start to
  `streaming`, one client frame, `record`/`recording` and an `ffprobe` read of
  the MP4. The AVD is the API 35 `google_apis` x86_64 one from
  `emulator-e2e.yml`, with a software AVC encoder and SwiftShader: it proves the
  install, update, protocol and container paths, not the phone's encoder or
  120 Hz panel.
- **One page for all three surfaces.** The `assets` job attaches both AARs with
  sources and javadoc, the client wheel and sdist, the APK, one
  `screenstream-<version>-checksums.txt` covering them and a CycloneDX SBOM. It
  also runs `actions/attest-build-provenance` for the APK, both AARs and the
  wheel, so `gh attestation verify <file> --repo MBanucu/screenstream` ties a
  download to this workflow. The SBOM is a component inventory with per-file
  SHA-256, not a transitive dependency graph: Central's and PyPI's signatures
  remain the library-level authority. The Maven files are staged in one flat
  directory before upload, because `upload-artifact` otherwise restores the two
  `build/m2repo` paths as subdirectories and the release page would get folders
  instead of files; on a backfill where Central already has the version, those
  files are fetched from Central rather than rebuilt. The signed Maven bundles
  are kept as the `maven-bundles` workflow artifact for 90 days, which is the
  audit window; a replay that builds nothing has none to keep.
- **Verify before publication.** A failed stage leaves the draft unpublished
  and names the stage that stopped. Nothing user-visible exists until the last
  job succeeds. `verify` is a fetch-back, not a re-read of the build directory:
  it checks the two `maven-metadata.xml` files and every `.aar`/`.pom`/sources/
  javadoc URL, parses the root POM to prove it names
  `android-control-surface:<version>`, downloads `screenstream-client==<version>`
  and runs all three console scripts in a clean venv, and downloads the attached
  APK to verify its published `sha256`, signer and badging. The resolved URLs
  and versions go on the run summary; any mismatch leaves the draft unpublished.
- **One dispatch is a backfill, not a shortcut.** `target: maven`, `pypi` or
  `apk` runs that stage and its prerequisites for an existing tag, through the
  same prepare, gates and verify; it never creates a second release event and
  never publishes the draft. A dispatch from a feature branch (see the tag
  provenance rule below) is refused.
- **`target: verify` is a dry run.** It builds both libraries, the APK, the wheel
  and the sdist, runs the manifest/signer/provider gates, installs the client,
  and runs the emulator capture gate — including an update over the previous
  published release — and **uploads nothing**: no release, no Central deployment,
  no PyPI upload, no asset. It is the way to exercise a workflow change without
  spending a version number, and it needs no `tag` input. It still signs the APK
  with the release key, because the signer is one of the gates.

Re-running is safe inside that one run: Central answers `already-published`
instead of failing, and the APK upload uses `--clobber` for the file it attached
before. PyPI is the exception — its filenames are permanent — so a retry there
is a different version, which [the half-release runbook](#when-a-stage-fails)
covers.

### Prereleases

A stable version must never reach Central or PyPI from a run marked as a
prerelease. There are two independent guards:

- the tag must be `v<major>.<minor>.<patch>`; `v0.4.0-rc1` fails the numeric
  check in `prepare` before anything is uploaded;
- if the GitHub release already exists with `prerelease: true`, `prepare` stops
  with `is marked prerelease; this pipeline publishes stable versions only`
  before Maven is reached. The draft it would have created is the only thing
  touched.

A release candidate therefore has no path through this pipeline. If an RC must
be published, it needs a real version number and a separate decision, not a
pre-release flag on this workflow. `verify` is the supported way to rehearse a
release without publishing.

### Tag protection and provenance

`refs/tags/v*` is protected by the repository ruleset **protect release tags**:
it blocks updates and deletions with no bypass actors, so a published version
can never be pointed at a different commit. `bash tools/protect-tags.sh` creates
the ruleset idempotently and needs repository admin:

```bash
bash tools/protect-tags.sh        # gh api POST repos/<repo>/rulesets
```

`prepare` also refuses to open the draft until the provenance is proven:

- the tag is annotated (`git cat-file -t` says `tag`, not `commit`), not a
  lightweight label;
- `git merge-base --is-ancestor <tag> origin/main` succeeds, so only a merged
  release ships;
- `ci` and `emulator-e2e` each have a completed/successful run for the tagged
  commit — v0.2.1 showed that "on main" alone is not enough, because its commit
  predated the control surface and still produced an APK;
- a `workflow_dispatch` runs from `main` or an existing `v*` tag and its `tag`
  input must already exist. A feature branch cannot dispatch its own copy of
  this workflow to publish.

## When a stage fails

Every stage is separate, so a failure leaves a known state. Read the failed job
before retrying; the table says what already exists.

| failed stage | what is left behind | what to do |
|---|---|---|
| `prepare` | nothing, or a draft with no assets | fix the tag/version/prerelease problem, then re-run. Nothing was uploaded. |
| `maven-central` | possibly `android-control-surface` only, or neither | fix the cause and run `gh workflow run release.yml -f tag=<tag> -f target=maven`. `publish.sh` prints `already-published` for the artifact that made it, so only the missing one is uploaded. A `--wait` timeout is not a failed release: it names the state and elapsed time, and the deployment may still be publishing, so check it with `bash publish.sh --status <id>` before retrying. Central is permanent: never change what an existing coordinate means. |
| `pypi` | both Maven artifacts PUBLISHED, maybe one PyPI file | Maven is done; re-dispatch `target=pypi`. Files already uploaded are skipped, so a partial upload completes instead of failing on the duplicate. A file that exists with different content still cannot be replaced: raise the version for the fix. |
| `apk` | the draft has no APK; the registries may still be publishing | fix the APK job and re-dispatch `target=apk`; the upload uses `--clobber`, so a partial attach is replaced. The draft stays unpublished. |
| `emulator` | the draft APK exists but is unproven | fix the cause, re-dispatch `target=apk` (or `target=all` for a full re-check). Do not publish around it: this is the install/update/capture proof. |
| `assets` | registries published, draft missing some files | re-dispatch `target=all`; every attach is `--clobber`, Maven answers `already-published` and PyPI skips the files it already has, so only assets are remade. |
| `verify` | everything is attached, nothing is public | fix the mismatch and re-dispatch `target=finish`: it re-verifies the existing draft and publishes it, without repeating the registries, the APK or the emulator gate. Do not flip the draft by hand; the point of `verify` is that publication only follows a green fetch-back. |
| `publish-release` | the draft is complete and verified | re-dispatch `target=finish`, or run `gh release edit <tag> --draft=false` after checking the run. No upload is repeated. |

### Resume a Maven-only failure

`publish.sh` uploads both artifacts first and then waits for both in one loop,
printing `already-published` for one that is already there, so the safe retry is
the same dispatch:

```bash
gh workflow run release.yml -f tag=v0.4.0 -f target=maven
```

`--wait` gives the combined wait 1800 s and polls every 5 s. Most of that budget
is Central's own `VALIDATED → PUBLISHED` sync, which is the slowest part of the
portal and took 566.1 s for screenstream on 0.4.0; the budget is at least twice
the worst wait observed. A timeout therefore does not mean the release failed:
the message names every deployment that is still not `PUBLISHED` and its state,
says they may still be publishing, and names `bash publish.sh --status <id>`,
which is the answer before any retry.

If the control surface published and screenstream did not, this publishes only
screenstream. If the POM named the wrong dependency version, Central already has
a coordinate that cannot be edited: fix the POM, bump the version, tag again.

### The Maven dependency window

Both artifacts are uploaded before either deployment is watched. For the
shorter of the two waits — about 7 minutes on 0.4.0's numbers — screenstream's POM
can name an `android-control-surface:<version>` that Central does not resolve yet.
That window is accepted, not overlooked:

- `verify` already retries a 404 for five minutes after `--wait` returns, for the
  same CDN lag; a consumer that arrives in this window is the same case, and the
  pipeline's own check waits it out.
- both artifacts are part of one release transaction with one version. The
  alternative — release the control surface, wait for it, then release
  screenstream — cost 7½ minutes on every release for a window of roughly 7
  minutes seen only by a consumer resolving the brand-new version.
- a `FAILED` on either deployment still fails the job, and the message names the
  deployment id and artifact (`deployment <id> FAILED validation; nothing was
  published: <artifact>-<version>`).

The next release's summary shows the saving: each `deployment <id> is PUBLISHED
after <n>s` line is that deployment's own wait, and `total wait: <n>s` is the
combined loop, which should sit near the larger line rather than their sum.

### Resume a PyPI-only failure

Central has both artifacts; only the client is missing. Re-dispatch
`target=pypi`. A filename already accepted for `0.4.0` can never be uploaded
again, even after a yank, so a bad wheel means a new version — never a retry of
the same one:

```bash
gh workflow run release.yml -f tag=v0.4.0 -f target=pypi
```

### Resume a late failure

Once both registries, the APK and the emulator gate have succeeded, the only
things left are the draft's files and the publication. Re-run just those
against the existing draft:

```bash
gh workflow run release.yml -f tag=v0.4.0 -f target=finish
```

`finish` re-runs `prepare` (which reuses the draft and re-checks that the tag is
annotated, on `main` and green), `verify` (Maven coordinates, the POM's
dependency version, the PyPI client in a clean venv, every attached asset's
checksum, the APK's signer and provider) and `publish-release`. It uploads
nothing to either registry and does not rebuild the APK.

### Remove a draft and abandon a version

A failed release is still a draft, invisible to users. To abandon it:

```bash
gh release delete v0.4.0 --yes     # drafts only; does not touch the tag
```

The tag is protected and must not be moved: point a new version at the fix
instead. Deleting the draft frees the release page, not the version number. If
Central or PyPI already accepted files for that version, the number stays spent;
`v0.4.1` is the next release.

### Yank on PyPI, nothing on Central

- **PyPI** has *yank*: `pip install screenstream-client==0.4.0` still works, but
  new resolution skips the file. Use the project's *Manage → Releases → Yank*
  page, or `POST https://pypi.org/pypi/screenstream-client/0.4.0/yank/` with an
  API token; `--undo` is the same endpoint with `.../unyank/`. Yanking is for a
  broken or unsafe file, not for replacing it. Deleting a release outright needs
  PyPI support and is not part of this runbook.
- **Maven Central is immutable.** A published coordinate cannot be yanked,
  edited or deleted by the maintainer. The only remedy is a new version; a
  bundle still in the staging repository may be dropped before it is released,
  but `publish.sh` waits for `PUBLISHED`, so a green job is already permanent.

### Mark a release broken

There is no "broken" flag on GitHub. Do all of these, in order:

1. Edit the release notes to lead with a warning and the fixed version:
   `gh release edit v0.4.0 --notes "BROKEN: use v0.4.1. <reason>"`.
2. Yank the PyPI file if the client is affected (above); leave the Maven
   coordinate in place and publish the fix.
3. If the APK is affected, remove it from the release page and say so in the
   notes: `gh release delete-asset v0.4.0 screenstream-0.4.0.apk --yes` (and its
   `.sha256`), then attach the fixed APK to the new release. Never re-sign the
   same version under the same tag.
4. Publish `v0.4.1` through the normal transaction, not by editing `v0.4.0`.

### Drill the dry run

`target=verify` is the rehearsal. Run it from `main`; it builds and gates
everything and uploads nothing:

```bash
gh workflow run release.yml -f target=verify
gh run watch "$(gh run list --workflow release.yml --limit 1 --json databaseId \
  --jq '.[0].databaseId')"
```

The run summary lists the built AARs, APK, wheel and sdist and the checks that
passed. It is also the check to run after changing this workflow, before a tag
is cut.

### The bump, tag and notes are one command

`tools/release.sh` writes the same version into `gradle/libs.versions.toml`,
`client/pyproject.toml`, the README's install line and the install examples in
[library.md](library.md). It runs the host tests and both library builds, then
commits, tags and opens the draft:

```bash
tools/release.sh 0.4.0 --dry-run   # change the files in place, print the plan
tools/release.sh 0.4.0             # host tests, build.sh, Gradle, commit, tag
tools/release.sh 0.4.0 --branch    # protected main: branch, push, open a PR
tools/release.sh 0.4.0 --tag-only  # after that PR merges: tag, open the draft
```

It refuses a dirty tree, a branch other than `main`, a version that does not
move forward, and a tag that already exists locally or on `origin`. On `main` it
waits for the `ci` and `emulator-e2e` runs of the bump commit, because
`release.yml` refuses a tag whose commit has not passed both. Only then does it
create the annotated tag and push it. After `prepare` opens the draft, the
script replaces the body with a short table of the three artifact versions (APK,
screenstream AAR/control surface and client) followed by GitHub's generated
notes for the merged pull requests since the previous tag. It never publishes:
the workflow publishes only after `verify`.

**The generated notes are the changelog.** There is no separate
`CHANGELOG.md`: the release page already has the merged PRs, and a hand-kept
second list would drift. If a longer curated history is needed later, start it
from the generated notes rather than maintaining both.

When `main` becomes protected, the script's `--branch` path stops after opening
the pull request; merge it, then run `tools/release.sh <version> --tag-only` on
`main`. That skips the bump and builds, waits for the merge commit's CI and
emulator runs, and creates the tag and draft.

## Releasing the app: the APK on GitHub

The app is not a Maven artifact, so its download is a GitHub release asset: the
`apk` job in `.github/workflows/release.yml` builds the APK for the tag being
released, signs it, checks its identity, and attaches it with a `sha256` beside
it to the draft. There is no separate `apk.yml` any more: a second workflow
starting on the release event could attach an APK to a release whose libraries
never published, which is exactly what v0.2.1 did.

```bash
git tag -a v0.3.0 -m "screenstream 0.3.0"
git push origin v0.3.0        # creates the draft and runs every stage
# backfill one stage for an existing tag, still through the gates:
gh workflow run release.yml -f tag=v0.3.0 -f target=apk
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

1. **Rehearse without a version**: `gh workflow run release.yml -f target=verify`
   builds both libraries, the APK, the wheel and sdist and runs every gate,
   uploading nothing. Do this before the first tag after a workflow change.
2. **Bump the version**: `tools/release.sh <version>` writes
   `gradle/libs.versions.toml` (`projectVersion`), `client/pyproject.toml`, the
   README and the [library](library.md) examples, runs the host tests and both
   builds, and commits. `test/test_client.py` keeps the catalog and the client
   agreeing, and `test/test_release_versions.py` fails if an install example
   drifts. Bumping by hand is the same four files.
3. **Tag the same number and push it**: `tools/release.sh` does this after the
   bump commit's `ci` and `emulator-e2e` runs pass, or by hand:
   `git tag -a v<version> -m "screenstream <version>"` and
   `git push origin v<version>`. That push is the one entry point. The workflow
   strips the leading `v`, so `v0.2.0` and `0.2.0` are the same version.
4. **The draft opens first**: prepare checks the tag against `libs.versions.toml`
   and `client/pyproject.toml` and creates the GitHub release as a draft. A tag
   that matches neither fails before any upload, and leaves no published
   release.
5. **Maven publishes**: `publish.sh` uploads both `android-control-surface`
   and `screenstream`, then one wait releases and watches both deployments,
   with `GRADLE_PUBLISH=1` so the bundle carries the Gradle `.module` beside the
   POM (six files per artifact). It needs the three required Maven secrets;
   without them the run
   stops at the check instead of uploading. The layout build runs under
   `gradle/actions/setup-gradle`'s cache, and a repository `429`/`503` is
   retried three times before anything is uploaded, so a registry limit costs a
   retry rather than a release attempt. The combined wait costs the slower
   deployment, not their sum; the accepted POM-dependency window is described
   [above](#the-maven-dependency-window).
6. **Then PyPI**: the `pypi` job builds `client/` and uploads with trusted
   publishing. It waits for Maven on purpose, because a PyPI filename can never
   be replaced.
7. **Meanwhile the APK**: `apk` needs only `prepare`, so it signs with the
   release keystore and attaches `screenstream-<version>.apk` plus its `sha256`
   to the draft while Maven and PyPI are still publishing. It compares the
   signer with `release/keystore.sha256`, parses the built APK's badging with
   `aapt2` and fails on a wrong `versionName`/`versionCode`, and refuses an APK
   without the control provider: a tag whose APK has no control provider must
   fail. The draft hides the early asset from users.
8. **The released APK runs**: the `emulator` job starts as soon as `apk` is
   done, downloads the draft asset,
   verifies its `sha256`, installs it fresh and updates over the previous
   published release, then proves `state=stopped`, `state=streaming`, one client
   frame and an `ffprobe`-readable MP4. A missing provider, a refused update or
   an empty MP4 fails the release before anything is published.
9. **Attach everything**: the `assets` job puts both AARs (with sources and
   javadoc), the client wheel and sdist, the APK, one
   `screenstream-<version>-checksums.txt` and a CycloneDX SBOM on the draft,
   attests the APK, AARs and wheel with `actions/attest-build-provenance`, and
   keeps the signed Maven bundles for 90 days. `gh attestation verify <file>
   --repo MBanucu/screenstream` checks a download.
10. **Verify, then publish**: `verify` resolves both Maven coordinates and the
   POM's dependency version, installs the published client from PyPI and runs its
   three scripts, downloads the APK to re-check its sha256, signer and badging,
   and verifies every attached asset against the combined checksum. Only when it
   succeeds does `publish-release` flip the draft to published. A failure at any
   stage names the stage and leaves the draft unpublished.
11. **Re-running is safe**: an already-published Maven version prints
    `deployment: already-published` and uploads nothing, and the APK attach uses
    `--clobber`, so retrying a half of the release does not fail on what already
    succeeded.

Before the first release, the outside-the-repository setup is: the verified
`io.github.mbanucu` namespace, the signing key on a keyserver, the portal user
token, the PyPI trusted publisher and `pypi` environment, and the three APK
keystore secrets. [library.md](library.md) covers the first three,
[client.md](client.md) the PyPI two, and this page the keystore.

## See also

[README](../README.md) · [client](client.md) · [app](app.md) · [library](library.md) · [control surface](control-surface.md) · [release](release.md) · [Termux build](termux-build.md) · [limits](limits.md)
