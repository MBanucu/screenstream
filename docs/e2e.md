# End-to-end runs: one directory, one clock, one recorder

A phone end-to-end suite starts screenstream, records the run, marks the
moments a check cares about, drives the UI and puts the phone back. Doing that
in every repository produced five different glues; this page is the contract
for the one helper that replaces them,
`screenstream_client.run.Run`.

The helper is host-side and standard-library only. It composes the control
surface in [control-surface.md](control-surface.md), the UI grammar in
[ui-stream.md](ui-stream.md#gestures) and the frame sidecar in
[client.md](client.md#the-recordings-frame-timeline). It does not encode a
video, parse a second time format or dispatch a gesture itself.

## A run

```python
from pathlib import Path
from screenstream_client.run import Run

with Run(
        serial="emulator-5554",                  # the caller picks the device
        out=Path("tests/out/run-1"),
        apk="out/screenstream-app.apk",          # the pinned release APK
        version="0.4.0",
        sha256="525f6f39759dc0bc3048f1056410a897f02876a3cd7ff3c115e41cc1d6d92a8c",
) as run:
    run.start()                                  # install, grant, launch, record
    run.mark("install-done")                     # one control call, device clock
    run.sequence("tap-text Continue", "wait-change 5000")
    run.tap_id("org.example:id/save")
    run.tap_text("Sign in")
    run.swipe(540, 1800, 540, 400, 300)
    snapshot = run.snapshot()                    # ui snapshot in the run dir
    run.mark("checked")
    run.stop()                                   # finalise, pull, restore
```

`Run.start()` is an instance method so the context manager can run `stop()` even
when the body raises. `serial=None` leaves the choice to adb's own default;
the helper never lists devices or guesses one. `record=False` skips the MP4,
and `ui_record=False` (`ui=False` is the same switch) skips accessibility and
makes `mark()` refuse: `ui_marker` is the control call that reads the device
clock, and it only answers while a UI recording is open.

The defaults pin the 0.4.0 APK while the package an adopter installs is 0.5.1.
Those are two different pins, and it is worth keeping them apart:

- the **package/library version** is the release you depend on
  (`pip install screenstream-client==0.5.1`, or the Maven coordinate);
- the **APK pin** is the exact file a run installs and names in `run.json`,
  checked by SHA-256 and by the installed `versionName`.

The default APK is still 0.4.0 because that is the app this helper was written
and tested against. 0.4.0 to 0.5.x changed the build and release plumbing, not
the app sources, so both speak the same protocol; but the helper's version
check is exact. To record with the 0.5.1 APK, pass `apk`, `version="0.5.1"` and
its `sha256` together — the three values always travel together. See
[the pin](#the-pin).

## The artifact layout

One run is one directory. A consumer reads the same names from every suite:

| path | what it is |
|---|---|
| `run.json` | the index: source, version, APK SHA, serial, `recording_from_ns`, started/stopped, marks, gestures, artifact names, restore bookkeeping |
| `screen.mp4` | the MP4 the app wrote; fragmented, so the `ftyp`/`moov` at the front make it play even if the run was killed |
| `screen.frames.csv` | the frame sidecar: `number,pts_ms,device_ns`, with `recording_from_ns` in its comments |
| `index.csv` | the UI recorder's index (`n,device_ns,wall_ms,revision,trigger,bytes,format`) |
| `events.ndjson` | the UI recorder's accessibility events |
| `ui-NNNNN.json`, `latest.json` | the UI recorder's snapshots |
| `actions.jsonl` | the gesture log the UI recorder wrote (`start_ns`, `end_ns`, `kind`, `detail`) |
| `snapshot-NN.json` | one-shot snapshots from `Run.snapshot()` |
| `frames/<mark>.png` | frames extracted by `Run.mark_frame()` |
| `install-N-window.txt`, `install-N-ui.xml` | the focused window and uiautomator hierarchy collected when install attempt N times out |

`run.json` has these top-level keys:

```
source contract version replaced_version apk apk_sha256 package serial started
stopped state record ui_record recording_from_ns recording_from_ns_initial
duration_ms marks gestures snapshots artifacts restore errors
```

`source` is `screenstream`; `version` and `apk_sha256` are the pinned program;
`replaced_version` is the different build the install removed, or `null`; `started`/`stopped` are host metadata, never used to place a mark. `marks` are
objects with `name`, the reply's unchanged `device_ns`, `offset_ns`,
`offset_ms`, `revision`, `n`, `at`, `note` and the extracted `frame`.
`gestures` are the control replies for `ui_sequence`, `ui_tap` and `ui_swipe`.
`artifacts` names the files relative to the run directory, and `restore` holds
the previous app-op, accessibility and install-verifier values, whether they
changed, the values read after the restore, and any error.

## Resuming in another process

`start` writes `run.json`; the object does not have to live in the process that
started it. `Run.attach(out)` reads that document and returns a normal `Run`:

```console
capture start --dir run --ui     # process 1: install, launch, record, write run.json
capture event check:1 --dir run  # process 2: Run.attach(run).mark("check:1")
capture stop --dir run           # process 3: finalise, pull, restore
```

```python
run = Run.attach("run")          # serial and pin come from run.json
run.mark("check:1")
run.stop()
```

`attach` does not install, launch or grant; it reads state and lets the caller
mark, act and stop. Unknown keys in the document are kept.

The fields it needs are the contract: `source`, `contract` (optional),
`version`, `apk`, `apk_sha256`, `serial`, `state`, `record`, `ui_record`,
`recording_from_ns`, `marks`, `gestures`, `snapshots`, `artifacts`, `restore`
and `errors`. A missing or malformed one, a `source` other than
`screenstream`, or a `contract` newer than this client's raises
`RunStateError` naming the field or the version. A document without
`contract` is a legacy file and resumes when those fields are present.

`state` is how the document says a run is open: `starting` and `running` are
open; `stopped` and `failed` are closed. Attaching a closed run is allowed and
`stop` is a no-op, so a second `capture stop` can neither finalise the MP4
twice nor restore the settings twice. `mark` and `snapshot` on a closed run
raise `RunError`.

## The clock

A mark is one control call, not a host timestamp:

1. `ui_marker` returns the device's `device_ns` and the snapshot revision.
2. `run.json` stores that number unchanged.
3. Its position in the MP4 is `device_ns - recording_from_ns`. The frame
   sidecar's `pts_ms` says exactly which recorded picture that is.

`recording_from_ns` comes from the `record` reply (or `status` while a slow
encoder is still seeding the file), and is checked again against the final
`recording` reply and the sidecar. There is no host/device fit and no drift
term: the same elapsed-realtime clock names the MP4's zero, the UI snapshots
and the marks.

```python
mark = run.mark("list-loaded")
print(mark.device_ns, mark.offset_ns)          # device clock, seconds into the MP4

ref = run.offset_at("list-loaded")             # FrameRef(offset, number, pts_ms)
if ref.number is None:
    print("no sidecar; the picture is at", ref.offset_s)
else:
    print("recorded frame", ref.number, "at", ref.file_seconds, "s")

frame = run.mark_frame("list-loaded")          # frames/list-loaded.png
```

`mark_frame` uses ffmpeg when it is installed; when it is not, the
`FrameError` carries the same `FrameRef`, so the caller's extractor uses the
same numbers instead of re-deriving them. The helper never grows an encoder.

## The pin

A different APK is a different program. `Run.start()` checks the file's
SHA-256 before touching the device, installs that exact file with
`adb install -r`, and then reads the installed `versionName`. A file whose SHA
is not the pin, or a package that reports another version, fails the run and
writes the failure to `run.json`. It never silently records a build the run did
not name.

If a different build is already installed, it is removed before the pin is
installed: `adb install -r` refuses an older `versionCode` with
`INSTALL_FAILED_VERSION_DOWNGRADE`, and the run names this file, not the one
that happened to be on the phone. `run.json`'s `replaced_version` carries the
removed build's `versionName` (it is `null` when nothing was replaced). The
replaced build is not restored afterwards, because the helper does not have its
APK; a suite that needs it again installs it itself.

An existing install of the same version is replaced (`-r`) so the process on
the phone is the file whose SHA was checked, not a package that happened to
have the same version. The app is not uninstalled afterwards unless
`uninstall=True` was asked for and the helper is the one that installed it; a
suite that shares a phone keeps the app for the next run.

Play Protect can hold that install open behind its "Send app for a security
check?" dialog, which adb cannot see and therefore only reports as a timeout.
The install reads `global verifier_verify_adb_installs`, sets it to `0`, and
puts the exact previous value back in a `finally`; a setting that was unset is
deleted again rather than left at zero. If an install still times out, the
helper writes `install-N-window.txt` and `install-N-ui.xml` into the run
directory. When those show `com.android.vending` and the prompt, it taps the
**Don't send** node selected by its text (not a fixed point) and retries the
install once. Any other stall, or a second stall, fails with the install
command, the focused window and the dialog text in the error.

## Consent and restore

The helper performs the adb recipe in
[ui-stream.md](ui-stream.md#enable-and-restore-with-adb) and the projection
app-op grant in [app.md](app.md), but it reads every value first and writes the
previous values back in `__exit__`:

- the `PROJECT_MEDIA` app-op, package and uid modes, read with
  `appops get` and set with `appops set` (the uid mode is what `--uid` writes,
  so both are recorded and both are restored);
- the `ACCESS_RESTRICTED_SETTINGS` app-op, package and uid modes, set to
  `allow` before the accessibility settings on API 33+ and restored after them
  (on API 32 and below the block records `skipped`);
- `secure enabled_accessibility_services` and `secure accessibility_enabled`,
  including the distinction between `null` (the setting had no value, so it is
  deleted) and an existing string or `0`;
- `global verifier_verify_adb_installs`, read before the install, set to `0`
  for it, and put back exactly; an unset value is deleted again.

The restore runs after a normal return, an exception and a `KeyboardInterrupt`.
`run.json`'s `restore` block says what the previous values were, whether the
helper changed them, and whether the commands to put them back succeeded. A
process killed with `SIGKILL` cannot run that teardown; the fragmented MP4 and
the `run.json` already written are still there, but the phone-side settings
must then be restored by hand with the recipe above.

`ui_record` is started with `truncate:b:true`, so the run directory is this
run's UI files and not an earlier run's appended numbering. `stop()` calls
`ui_record off:b:true`, pulls the UI directory, finalises the recording, pulls
the MP4 and its sidecar, and then restores. Each step is attempted even when an
earlier one failed; the MP4 that exists is pulled even if the final `recording`
reply was an error.

## The six contract points

A run made through the helper satisfies the epic's contract
([#102](https://github.com/MBanucu/screenstream/issues/102)):

1. **Pixels** — the pinned screenstream APK is the only source. The run records
   with the control surface's `record`/`recording` calls; `run.json` names
   `source=screenstream`, the version and the APK SHA. `screenrecord` and
   `screencap` are not a source and the helper has no fallback to them.
2. **Events** — `ui_record` is on for the run and the accessibility service is
   enabled for it, then the two secure settings are restored exactly. The run
   directory holds `index.csv`, `events.ndjson`, the snapshots and
   `actions.jsonl`.
3. **Actions** — `ui_tap`, `ui_swipe` and `ui_sequence` with selectors
   (`tap-id`, `tap-text`, `wait`, `wait-gone`, `wait-change`, `wait-quiet`).
   New gesture code does not derive coordinates from a dump and tap them, and
   does not sleep where an event wait exists. The install-time Play Protect
   dialog is the one system-dialog exception: it is outside the app's control
   provider, so the helper selects its **Don't send** node by text and taps
   that node's own bounds (see [the pin](#the-pin)). A sequence is sent as one
   `adb shell` argument: `Run` quotes the command with `shlex.join` and hands
   adb a single string, so a two-word selector stays one selector instead of
   becoming two device-shell commands.
   See [#106](https://github.com/MBanucu/screenstream/issues/106).
4. **Anchor** — every milestone stores the control reply's `device_ns`; the
   picture is `recording_from_ns + pts`. One clock, no host/device fit.
5. **Artifacts** — one run directory with the MP4, the UI files, `run.json` and
   the mark-to-frame map, uploaded by CI. A failure links to its frame.
6. **Restore** — the projection app-op, the accessibility settings and the
   install verifier go back to their recorded values even when the run fails.

## What a phone run must show

The host suite covers the code without a phone (`test/test_run.py` and the fake
`adb`). One recorded run per release is still required, and it must show:

- [ ] the pinned APK installs on a phone that did not have it, and the
      `run.json` names its version and SHA;
- [ ] `record=true` produces a playable `screen.mp4` and a `screen.frames.csv`
      whose `recording_from_ns` equals the run's;
- [ ] a `mark()`'s `device_ns` appears unchanged in `run.json` and its
      `offset_ns` lands inside the MP4;
- [ ] `ui_record` writes `index.csv`, `events.ndjson`, snapshots and
      `actions.jsonl`, and `snapshot()` writes one file into the run directory;
- [ ] after the run the projection app-op and both accessibility settings read
      the values they had before it, and `restore.restored` is true;
- [ ] a body that raises still leaves the MP4, `run.json` and a true restore;
- [ ] `mark_frame()` extracts the picture the mark names.

## Tests and versioning

```bash
python3 -m unittest discover -s test -p 'test_run.py' -v
python3 -m unittest discover -s test -v          # the whole host suite
```

`test/fakeadb.py` is the fake device: it answers the control surface, `pm`,
`dumpsys`, `appops`, `settings`, `am` and `pull`, and records every argv. No
test needs a phone; the ffmpeg extraction test skips when ffmpeg is absent.
`test_run.py` also starts a run, resumes its document in a second `Run`, marks
and stops it, and checks the legacy (no `contract`) and newer-contract paths.

The helper is a new module in the existing `screenstream-client` distribution.
The package's version is the release version and is bumped by
`tools/release.sh`, not per module, so this change needs no version bump; the
next release carries the module to PyPI.

## See also

[README](../README.md) · [client](client.md) · [app](app.md) ·
[ui stream](ui-stream.md) · [control surface](control-surface.md) ·
[release](release.md) · [limits](limits.md)
