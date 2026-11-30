# Documentation

One page per surface, and this page routes to them. The
[front page](../README.md) has the project's properties, one install line per
surface, and the consent promise; every page below starts from the same place
and links back.

## Routing

The whole host suite is `python3 -m unittest discover -s test -v`; the commands
below narrow it to one surface. `ci/` is the exception: its shell checks need a
phone or an emulator, while the hosted workflows run them.

| surface | directory | page | test command |
|---|---|---|---|
| Python client | `client/` | [client.md](client.md) | `python3 -m unittest discover -s test -p 'test_*client.py'` |
| The app | `app/` | [app.md](app.md) | `python3 -m unittest discover -s test -p 'test_ui*.py'` |
| The library | `src/` | [library.md](library.md) | `python3 -m unittest discover -s test -p 'test_fmp4.py'` |
| Control surface | `android-control-surface/` | [control-surface.md](control-surface.md) | `python3 -m unittest discover -s test -p 'test_control.py'` |
| UI stream | `src/` + `app/` | [ui-stream.md](ui-stream.md) | `python3 -m unittest discover -s test -p 'test_ui*.py'` |
| End-to-end run | `client/` + `test/` | [e2e.md](e2e.md) | `python3 -m unittest discover -s test -p 'test_run.py'` |
| Limits | all | [limits.md](limits.md) | `python3 -m unittest discover -s test -p 'test_ui_docs.py'` |
| Release | `ci/` | [release.md](release.md) | `python3 -m unittest discover -s test -p 'test_release_workflow.py'`<br>`python3 -m unittest discover -s test -p 'test_apk_gate.py'`<br>`python3 -m unittest discover -s test -p 'test_release_versions.py'` |
| Termux build | `tools/` | [termux-build.md](termux-build.md) | `gradle --offline :android-control-surface:test` (on the phone) |

## Surfaces

- **Python client** — `client/` is the installable `screenstream-client`; its
  offline tests are `test/test_client.py` and `test/test_ui_client.py`, run
  with `python3 -m unittest discover -s test -p 'test_*client.py'`.
- **The app** — `app/` is the activity and manifest that put the capture on a
  phone; the UI tests run with
  `python3 -m unittest discover -s test -p 'test_ui*.py'`, and the consent
  launch and the recording fields are pinned by `test_control_launch.py` and
  `test_recording.py`.
- **The library** — `src/` is the AAR's Java (the capture, the frame writers,
  the accessibility UI stream); the fragmented MP4 parser is covered by
  `python3 -m unittest discover -s test -p 'test_fmp4.py'`.
- **Control surface** — `android-control-surface/` is the separate AAR and the
  frozen contract; `python3 -m unittest discover -s test -p 'test_control.py'`
  parses the same replies without a phone, and
  `gradle :android-control-surface:test` runs its JVM tests.
- **End-to-end run** — `client/screenstream_client/run.py` is the host-side run
  helper: start, record, mark, act, stop and restore, with one artifact layout.
  Its deviceless tests are `python3 -m unittest discover -s test -p
  'test_run.py'`; the page is [e2e.md](e2e.md).
- **Tests** — `test/` is the host suite itself, run whole with
  `python3 -m unittest discover -s test -v` (the device check in
  `test/test_device_wire.py` is skipped unless `SCREENSTREAM_DEVICE=1`, and
  the emulator gate is not part of it).
- **CI** — `ci/` is the emulator end-to-end check; `ci/emulator-e2e.sh` needs
  a booted AVD, while the workflow text it drives is checked offline by
  `test/test_emulator_e2e.py` with the host suite.

## Keeping this current

Every page in `docs/` is a row above and a row in the front page's *Where to
go* table; a new page is added to both in the pull request that adds it.
`test/test_docs_index.py` fails if a page is missing from either table, or if
a relative link or heading anchor in the README or a page stops resolving.

Install-line versions in the front page's `implementation(...)` and in
[library.md](library.md) are bumped by `tools/release.sh`, which also writes the
catalog and the client; `test/test_release_versions.py` fails when they drift,
and `test/test_client.py` keeps the catalog and the client agreeing. The
[release checklist](release.md#release-checklist) is the manual path for a
maintainer who cannot run the script.

## See also

[README](../README.md) · [client](client.md) · [app](app.md) ·
[library](library.md) · [control surface](control-surface.md) ·
[release](release.md) · [Termux build](termux-build.md) ·
[UI stream](ui-stream.md) · [end-to-end run](e2e.md) · [limits](limits.md)
