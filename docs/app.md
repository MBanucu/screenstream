# The app, on the phone

The app is the capture: install it, grant the projection once per run, and it
serves the screen on a loopback port and can write an H.264 MP4 beside it. This
page is for someone using a phone, including the headless, scripted paths over
adb.

The [front page](../README.md) has the one-line install; the socket and the
Python side are in [client.md](client.md), the embeddable AAR is in
[library.md](library.md), and the provider's frozen contract is
[control-surface.md](control-surface.md).

## As an app, for adb access

```bash
bash build.sh apk                      # out/screenstream-app.apk
adb install -r out/screenstream-app.apk

# With a screen: tap the icon, or start the UI.
adb shell am start -n io.github.mbanucu.screenstream.app/.StreamUiActivity

# Without one: the library's activity, which asks, starts, and records.
adb shell am start -n io.github.mbanucu.screenstream.app/io.github.mbanucu.screenstream.ScreenStreamActivity \
    --ez record true
adb forward tcp:7200 tcp:7100          # 7200, not 7100: see the note below
python3 client/stream.py --port 7200 --seconds 5 --png out/stream
adb shell am start -n io.github.mbanucu.screenstream.app/io.github.mbanucu.screenstream.ScreenStreamActivity \
    --ez stop true
```

The UI has the two halves: **Start**/**Stop** for the capture, **Record**/**Stop
recording** for the MP4, a half-size switch, and the state the service reports —
frame size, changed frames, port, and how much has been written. Tapping the icon
and starting it from adb are the same thing: the system asks for the display, and
once it is granted the app serves the screen and records it until the capture is
stopped, from the notification, from the UI, with `--ez stop true`, or by
force-stopping the app.

The same screen has a **UI stream (accessibility)** row for the separate
accessibility grant, which the app does not own: it shows `off`, or `on (test
phone only; see the docs)` when the system has bound the service, and its
**Accessibility settings** button opens `Settings.ACTION_ACCESSIBILITY_SETTINGS`
with no data and no component, so a person lands on the system's screen. The row
reads the state from `AccessibilityManager` and never writes the secure setting,
enables nothing and adds no permission; the line beside it is the standing grant
in one sentence, and [ui-stream.md](ui-stream.md) is the long version.

The adb commands go to `ScreenStreamActivity`, not to the UI activity, because
each `am start` makes a fresh instance of it: starting a *running* activity again
is delivered as `onNewIntent`, which is not a path a script can rely on. Adb's
`--ez record true` records into the app's `recordings/` directory; the path is in
the state file. For an unattended run with no tap, and an answer that is only
`streaming` after the first frame, use **Recording headlessly on a fresh device**
below.

**A note on the port.** `adb forward tcp:7100 tcp:7100` collides when the machine
holding adb is the phone itself (Termux, say): the forward's listener and the
stream's listener are the same loopback port, and the capture fails to bind. Use
`7200` on the host side, as above, and `--port 7200` for the client. The control
surface below can instead ask the stream for an ephemeral port with `--extra
port:i:0` and report the one it got.

### Driving it from a script

`am start` is one-shot: it returns before the capture is up, and the port used to
be a constant. The app also exposes a `ContentProvider`, which a shell can call
synchronously and which starts the app on demand:

```bash
AUTH=content://io.github.mbanucu.screenstream.control

adb shell content call --uri $AUTH --method status
adb shell content call --uri $AUTH --method grant
adb shell content call --uri $AUTH --method start \
    --extra port:i:0 --extra encoded_port:i:0
adb shell content call --uri $AUTH --method record
adb shell content call --uri $AUTH --method recording
adb shell content call --uri $AUTH --method stop
```

`status` works from a fresh process, including after a reboot, and says
`state=stopped` without the app having been launched first. `start` takes these
extras:

| extra | default | meaning |
|---|---|---|
| `port:i:N` | `7100` | raw port; `0` asks the kernel for a free one |
| `encoded_port:i:N` | `7101` | H.264 port; `0` asks the kernel for a free one |
| `scale:i:N` | `1` | `2` captures at half size |
| `timeout_ms:i:N` | `20000` | how long to wait for the first frame |

`start` replies only when the first composited frame has arrived (a still screen
still produces those), with `state=streaming` and the port it actually bound. It
answers `state=failed`, a `why` line and `code=400` when the capture or its port
did not come up; a capture that is live but has produced no frame is failed too,
never called streaming. When the missing piece is the grant, the answer is
`state=waiting_for_grant`, `reason=dialog`, and the exact `command=` that would
grant it. Asking for a start while something is already streaming does not make a
second listener: the reply is the running port, once that capture's first frame
has arrived. A bind error names the port that was in the way, so two runs can
follow one another on different ports without either silently reusing 7100.

`start` needs a visible app. A provider call has no window of its own, and from
Android 10 the platform refuses to launch an activity from the background:
`startActivity` returns normally, logcat says `Background activity launch
blocked`, and the consent activity never opens. The provider watches for that
activity to resume and, when it has not within **5 s**, answers `code=400`,
`state=failed`, `reason=launch_blocked`, with the foreground requirement in
`detail=` and the explicit command in `command=`. It does not report a dialog
that was never shown. The explicit route is the one the CI gate uses:

```bash
AUTH=content://io.github.mbanucu.screenstream.control
PKG=io.github.mbanucu.screenstream.app

adb shell am start -W -n $PKG/io.github.mbanucu.screenstream.ScreenStreamActivity \
    --ei scale 1 --ei port 0 --ei encoded_port 0
adb shell content call --uri $AUTH --method start \
    --extra port:i:0 --extra encoded_port:i:0
```

The activity asks for the projection, or takes the app-op route, and starts the
service; the following `start` sees the live capture and returns `state=streaming`
once the first frame arrives. Starting the provider first and the activity a
moment later also works, which is what the gate does: the provider keeps waiting
while the activity becomes the visible consent. On releases before Android 10
the platform does not block the launch, so the launch bound is not applied and a
start whose activity never resumes keeps the full-timeout
`waiting_for_grant`/`reason=dialog` answer.

Every `status` and `start` reply also carries `grant=yes|no|unknown` and
`grant_route=appop|dialog|none|unknown`. `grant=yes` means the projection can be
issued without a tap: a standing app-op or a capture that is already running.
`grant=no` means the system would ask, and `unknown` means this build could not be
asked. A `start` can still answer `state=waiting_for_grant` after `grant=yes`:
some builds allow the app-op but show the dialog anyway. That reply reports the
observed outcome as `grant=no`, `grant_route=dialog`, with `appop=yes` and a
`detail=` line recording that the platform ignored the op. Treat a waiting start
as no usable grant even if `grant` said yes before it. `grant` reports the same
without starting anything, and adds the `command=` that sets the app-op and a
`revoke_command=` for after the run:

```bash
python3 client/control.py grant
```

The reply is a Bundle with `code` (`0` for a successful call, `400` for one that
could not do what was asked) and `data`, one `key=value` line per field in the
state file's vocabulary:

```
Result: Bundle[{code=0, data=state=streaming
port=43127
protocol=2.0
encoded_port=43128
frames_looked=8
frames_changed=3
recording=-
recorded_frames=0
recording_from_ns=0
recording_from_ns_state=none
grant=yes
grant_route=appop
}]
```

`status` includes at least `state`, `port`, `protocol`, `encoded_port`, `frames_looked`,
`frames_changed`, `frames_sent`, `frames_skipped`, `recording`,
`recorded_frames`, `recording_from_ns`, `recording_from_ns_state`, `grant` and
`grant_route`. It also carries the UI stream's `ui_port`, `ui_clients` and
`ui_dropped`. `record` starts an MP4 in the app's `recordings/` directory and
replies with its path in `recording`; if no composited frame has arrived yet it
refuses with `code=400`, `reason=no_composited_frame` and no `recording` path.
`recording` ends that file, waits for its last fragment and frame timeline and
adds `recording_file=` with the path it wrote. `stop` ends the capture, finalising a recording first, waits
until the reply says `state=stopped`, and adds `recording_file=` if a recording
was being written.

`client/control.py` wraps the call and parses the Bundle:

```bash
python3 client/control.py start --port 0 --encoded-port 0
python3 client/control.py status
```

Only adb shell, root, system and the app itself may call the provider; any other
caller gets `code=403` and an `error=` line. The projection dialog is still the
system's, but there is a headless path: `adb shell appops set --uid <package>
PROJECT_MEDIA allow` before a run, where the platform honours it. The block below
does that, verifies it with `grant=yes`, and revokes it afterwards; a dialog
clicker from an accessibility service remains a fallback, not a requirement. The
intents and the state file are unchanged and remain the debug record; the provider
is the documented path for automation.

The provider's gate, reply format, escaping and `content call` parser are not
screenstream's own any more: they live in the `android-control-surface` library
described in [library.md](library.md), and
[control-surface.md](control-surface.md) is the frozen contract (schema 1).
Existing `content call --method ...` output is unchanged, including the keys,
the `code` values and the one-line escaping.

### Snapshots and events, one shot at a time

The accessibility service is the UI stream's source. It is declared by the app
but never enabled by install, by `start` or by a control method: the launcher's
**UI stream (accessibility)** row opens the system screen, where it is turned on
(or use the documented secure-settings recipe) before using these. With it off,
`ui` answers `state=failed` and `why=accessibility off` and changes nothing. The
consent, redaction and wire contract is in [ui-stream.md](ui-stream.md).

```bash
AUTH=content://io.github.mbanucu.screenstream.control
PKG=io.github.mbanucu.screenstream.app

# One snapshot, as xml (the default), json or text.
adb shell content call --uri $AUTH --method ui --extra format:s:json
adb pull "/sdcard/Android/data/$PKG/files/ui/snapshot.json" out/snapshot.json

# The last events, newest last: 32 by default, at most 512.
adb shell content call --uri $AUTH --method ui_events --extra n:i:32

# A cheap poll: is it on, which revision, how many events, how many clients.
adb shell content call --uri $AUTH --method ui_status

# The live stream: snapshots and events on 127.0.0.1:7102.
adb shell content call --uri $AUTH --method ui_start \
    --extra port:i:7102 --extra events:b:true --extra formats:s:json
adb shell content call --uri $AUTH --method ui_stop

# One gesture, or a whole script in one call, on the same grant.
adb shell content call --uri $AUTH --method ui_tap --extra x:i:540 --extra y:i:1200
adb shell content call --uri $AUTH --method ui_sequence \
    --extra 'script:s:tap 540 1200; text Alice; tap-id save; wait text=Saved 3000'
```

`ui` takes `format:s:xml|json|text` (default `xml`), `to:s:<path>` and
`scope:s:app|all` (default `app`, the app in front and its own dialogs; `all`
includes other packages' windows such as the projection permission dialog).
Without `to` it writes
`files/ui/snapshot.<ext>` in the app's external files directory
(`Android/data/<package>/files/ui/`), which `adb pull` can read; a relative `to`
is under that directory, and an absolute `to` must be inside the app's files or
cache directories. Anything else is a `400` and writes nothing. The file is
staged in a temporary beside the target and renamed, so a reader never sees half
a dump; `bytes` is the size of the file now at `path`.

The reply is `state=ok`, `format`, `device_ns`, `revision`, `bytes` and `path`.
The snapshot is never inline: the reply grammar is one `key=value` line per
field, so multi-line XML cannot be carried, and a path is what `adb pull` and the
harness already use.

`ui_events` replies one `event=<json>` line per event, newest last. A line has
`v`, `n`, `device_ns`, `event_time_ms`, `type`, `type_name`, `package`, `class`,
`content_change_types`, `window_id` and `snapshot` (the revision the event
caused, or `null` when the burst was coalesced). It carries no view text or
password content. `since:l:<revision>` asks for events after the newest one whose
snapshot is at or before that revision; `n:i:0..512` bounds the answer.
`ui_status` is the cheap answer before a read: `ui=on|off`, `revision`,
`snapshot_ns`, `events`, `clients`, and `ui_port`, `ui_clients` and
`ui_dropped`. `ui_port` is the live stream's bound port, or `-` when it is not
serving; `ui_clients` is the same number as `clients` (kept for #35 readers), and
`ui_dropped` counts messages dropped for subscribers that fell behind. The
`record`, `record_path`, `record_format`, `record_n`, `record_bytes`,
`record_max` and `record_why` fields describe a file recording; `record_why` is
`-` while it runs and the one-line reason after it stops.

`ui_tap`, `ui_swipe` and `ui_sequence` are the gesture methods. They answer the
capture app's result code in `result` (`0` done, `1` a step failed, `2` refused,
including the service being off), `state`, `step`, `steps`, `instruction`, `why`,
`revision` and `device_ns`; a failed step names itself and the snapshot read at
the failure. The grammar is in [ui-stream.md](ui-stream.md#gestures). Every
instruction also lands in `actions.jsonl` beside the recording, described below.

### Recording a run to files

`ui_record` writes snapshots and events into the app's external files directory,
so a run can be re-read after the phone is gone. The layout is:

```
Android/data/$PKG/files/ui/
  index.csv        n,device_ns,wall_ms,revision,trigger,bytes,format
  events.ndjson    one #33 event line per line, byte for byte
  actions.jsonl    one gesture instruction per line, start_ns..end_ns
  ui-00001.json    one snapshot per n, in the format chosen at record time
  ui-00002.json
  latest.json      the newest, overwritten atomically
```

`trigger` is `start` for the first read of a run, `change` for a debounced
accessibility change, `request` for an explicit `ui` call and `clock` for a
`ui_marker`. `wall_ms` is the host-independent wall clock at the read;
`device_ns` is the value that joins to a frame. A run stops at the byte ceiling
without filling the card: the writer closes the append streams and `ui_status`
reports `record=off` and `record_why=ceiling`.

`actions.jsonl` is written by `ui_tap`, `ui_swipe` and `ui_sequence`, whether or
not a snapshot recording is open, and every line is one instruction with exactly
`start_ns`, `end_ns`, `kind` and `detail`:

```json
{"start_ns":97123456789012,"end_ns":97123456789062,"kind":"tap","detail":"tap 540 1200"}
```

`start_ns` and `end_ns` are `elapsedRealtimeNanos()`, the snapshot clock, so an
action joins to `index.csv` and to a frame by `device_ns`; `kind` is the verb
and `detail` is the instruction as written, with ` — failed` appended when it
stopped the run. While a recording is open its writer thread appends and flushes
one line at a time; with none open the control thread writes the same line. The
action lines count toward the same directory ceiling as snapshots and events, so
a full card stops the run before it fills up. The gesture grammar, its selectors
and its safety rules are in [ui-stream.md](ui-stream.md#gestures).

```bash
# Record json (the default) until stopped, then pull the whole directory.
adb shell content call --uri $AUTH --method ui_record
adb shell content call --uri $AUTH --method ui_marker   # optional clock marker
adb shell content call --uri $AUTH --method ui_record --extra off:b:true
adb pull "/sdcard/Android/data/$PKG/files/ui" out/ui

# xml, text, or all three files per revision; 64 MB ceiling; start at n=1.
adb shell content call --uri $AUTH --method ui_record \
    --extra format:s:all --extra max:i:67108864 --extra truncate:b:true

# Delete the directory (and the one-shot snapshot.<ext> files) when done.
adb shell content call --uri $AUTH --method ui_clear
```

`ui_record` takes `format:s:json|xml|text|all` (default `json`),
`max:i:<bytes>` (default 268435456) and `truncate:b:<true|false>`.
`off:b:true` closes the files and leaves them; a second start without `truncate`
returns the run already open, and `truncate` deletes the old run's files before
starting at `n=1`. The directory keeps the group bits it is created with
(`0770`, group `ext_data_rw` on a device), because that is how `adb shell` and
the harness pull the run. That is still private: from Android 11 the
`Android/data/<package>` tree is per-app through the FUSE mount, so another app
cannot read it whatever the directory mode says; only the app, root and the
`ext_data_rw` shell group can. One writer thread appends events with a flush per
line and writes snapshots through a temporary and a rename, so the accessibility
thread never waits for the disk; a killed process leaves a readable index and
event log with at most one partial last line. `ui_start` can also start the
recording with `--extra record:b:true`, `record_format:s:json`,
`record_max:i:<bytes>` and `record_truncate:b:<true|false>`; `ui_stop` closes
it.

### The live UI stream on 7102

`ui_start` is the UI side of `start`: it binds **127.0.0.1:7102** by default,
independently of 7100/7101, and a subscriber gets the current snapshot first and
then every newer revision. It takes:

| extra | default | meaning |
|---|---|---|
| `port:i:N` | `7102` | UI port; `0` asks the kernel for a free one |
| `events:b:B` | `true` | send accessibility events as well as snapshots |
| `formats:s:L` | `json` | comma list of `xml`, `json`, `text`; one snapshot message per format per revision |
| `history:i:N` | `0` | replay at most the last N events to a new subscriber |
| `record:b:B` | `false` | also start a UI recording |
| `record_format:s:L` | `json` | recording format: `xml`, `json`, `text` or `all` |
| `record_max:i:N` | `268435456` | recording byte ceiling |
| `record_truncate:b:B` | `false` | delete the previous recording and start at `n=1` |

A second `ui_start` returns the running stream and its `ui_port` instead of
binding a second port. `ui_stop` is idempotent and does not touch the pixel
stream or the encoded stream; it closes a UI recording and leaves its files.
Both answer `state=failed` and `why=accessibility off` when the service is off,
and neither enables it. The stream also stops when the accessibility service is
destroyed.

From another machine, forward the UI port the same way as the others:

```bash
adb forward tcp:7202 tcp:7102
```

The wire is the pixel stream's shape: a fixed **44-byte big-endian header**,
then the UTF-8 payload, then the next header. A snapshot payload is exactly the
bytes `ui` writes for that format; an event payload is exactly the JSON line
`ui_events` returns.

| offset | size | field |
|---|---|---|
| 0 | 4 | magic `SSUI` |
| 4 | 2 | version `1`; a reader refuses another major version |
| 6 | 2 | flags: bit 0 snapshot, bit 1 event; other bits are ignored |
| 8 | 8 | `device_ns`: elapsed realtime at the read, or event receipt |
| 16 | 8 | `event_time_ms`: the latest event's uptime, or the read's; `0` before any event |
| 24 | 8 | `revision`: monotonic; `0` for an event that caused no snapshot |
| 32 | 4 | format: `0` xml, `1` json, `2` text, `3` event-json |
| 36 | 4 | type: the `AccessibilityEvent` type, `0` for a snapshot |
| 40 | 4 | payload length in bytes |
| 44 | ... | payload |

A wrong magic or version is refused before the payload is read; a new field is a
version 2 header, never a reinterpretation of version 1. The full protocol,
consent and redaction contract is in [ui-stream.md](ui-stream.md).

Fan-out is one read and one encode per revision, copied to every subscriber. A
subscriber that falls behind loses the middle: its snapshot mailbox keeps only
the newest revision, its event queue is bounded and drops the oldest, and
`ui_dropped` counts what was lost. A socket that makes no write progress for
about two seconds is disconnected with its drop count in the log rather than
buffered in memory. The accessibility worker only enqueues; a subscriber's own
thread writes its socket.

### Recording headlessly on a fresh device

One copy-pasteable run: install, opt into the app-op for this run, start only
after the first frame, record, pull the file, and put the grant back. The
`client/control.py` calls exit non-zero when the provider's `code` is 400, so the
block stops instead of recording a black video.

```bash
set -euo pipefail
PKG=io.github.mbanucu.screenstream.app

bash build.sh apk
adb install -r out/screenstream-app.apk

# Opt-in, per run: let the platform skip the projection dialog. The app does not
# ask for this on install and this block revokes it at the end.
adb shell appops set --uid "$PKG" PROJECT_MEDIA allow
grant=$(python3 client/control.py grant)
printf '%s\n' "$grant"
printf '%s\n' "$grant" | grep -qx 'grant=yes'          # verification

# A provider call has no window, so from Android 10 the platform blocks the
# consent activity it would launch. Start that activity explicitly (the app-op
# skips its dialog), then ask the provider for the synchronous reply.
adb shell am start -W -n "$PKG/io.github.mbanucu.screenstream.ScreenStreamActivity" \
    --ei scale 1 --ei port 0 --ei encoded_port 0

# Start returns only after the first composited frame; port 0 asks for a free one.
python3 client/control.py start --port 0 --encoded-port 0
python3 client/control.py record

sleep 10                                 # the run to record

python3 client/control.py recording      # waits for the last fragment, prints recording_file=
python3 client/control.py stop
mkdir -p out/recordings
adb pull "/sdcard/Android/data/$PKG/files/recordings/." out/recordings/

# Leave the device asking through the dialog again.
adb shell appops set --uid "$PKG" PROJECT_MEDIA default
```

`grant=yes` is the assertion to make before recording; `grant=no` or
`grant=unknown` is a reason to fail the run rather than start it. If the app-op is
not honoured on a device, `start` returns `state=waiting_for_grant` with
`reason=dialog` and the command that would grant it, and no stream is claimed.
A run that forgets the explicit `am start`, or has no visible app at all, instead
gets `reason=launch_blocked` after 5 s; that is a different failure, and the
message names the `am start` line above.

**The fallback is a dialog, not a second APK.** When the app-op route is refused,
a person can tap **Start now**; an unattended run can accept the same dialog with
`adb shell input tap X Y` after finding the button's bounds with `adb shell
uiautomator dump /sdcard/window.xml`, or with an accessibility service wired to
`ScreenStream.setDialogClicker` (the probe's `acceptScreenCaptureDialog`). The
result is `grant=yes` with `grant_route=dialog`. None of that is required when
`grant=yes grant_route=appop` is already the answer.

What it is doing is in `Android/data/io.github.mbanucu.screenstream.app/files/screenstream.txt`:

```
state=streaming          stopped, streaming, failed; waiting_for_grant is a
                         control reply, not a state written here
port=7100                the raw port bound; 7100 unless a start asked for another
size=1440x3200           the frame size, after scale
scale=1
format=rgba8888
frames_looked=            composited frames seen
frames_changed=           frames that differed from the one before
frames_sent=              frames handed to consumers
frames_skipped=           frames dropped because every buffer was in use
clients=                 socket consumers attached
taps=                    in-process consumers attached
recording=               the MP4 being written, or - when there is none
recorded_frames=         frames written to it (or to the last one)
recorded_ms=             its length so far, from the last frame written
recording_from_ns=       the file's zero on the stream's clock: a frame's
                         timestamp minus this is where its picture is in it.
                         - while a running recording has no frame yet
recording_from_ns_state= known when recording_from_ns is a real device
                         timestamp, unknown while a recording has no frame,
                         none when no recording has run
encoded_port=            the encoded stream's bound port, or - when it is not serving
encoded_clients=         viewers attached to it
encoded_frames=          samples the encoder produced for them
encoded_bytes=           bytes written to all of them together
encoder=                 the encoder component in use, e.g. c2.mtk.avc.encoder
                         for the phone's hardware one, or - when none is running
ui_port=                 the live UI stream's bound port, or - when it is not serving
ui_clients=              subscribers attached to the live UI stream
ui_dropped=              messages dropped for UI subscribers that fell behind
record=                  on or off: whether a UI recording is being written
record_path=             the UI recording directory, or - when there has been none
record_format=           json, xml, text or all, or - when there has been none
record_n=                the newest recorded snapshot number, 0 before the first
record_bytes=            bytes in the recording directory
record_max=              the byte ceiling in force
record_why=              - while recording, otherwise the stop reason (stopped,
                         ceiling, accessibility off)
```

### The emulator capture gate in CI

`.github/workflows/emulator-e2e.yml` runs `ci/emulator-e2e.sh` on every push to
`main` and on `workflow_dispatch`. It is a post-merge check that a merged change
still brings up a capture on a real Android runtime. A push always runs the
headless `appop` route; a dispatch can select the dialog route instead:

```sh
gh workflow run emulator-e2e.yml -f grant_route=dialog
```

The gate:

- A fresh API 35 `google_apis` `x86_64` AVD on `ubuntu-24.04`, with the KVM udev
  rule, and a **20-minute** job cap. The screen is set to **1440x3200 at 560
  dpi** (411x914 dp) by `ci/emulator-display-profile.sh` as the action's
  `pre-emulator-launch-script`, so the display exists before boot; the test never
  calls `wm size` under a live capture.
- The script refuses to pass without an `emulator-*` serial in the `device`
  state, builds the APK with `build.sh apk`, and installs it. A missing emulator
  or a physical phone is a failed run, not a skipped one.
- On the `appop` route (the default, and the only route on a push) it first
  takes the documented headless consent route: `appops set --uid <package>
  PROJECT_MEDIA allow`, verifies the UID mode with `appops get`, then verifies
  `grant=yes` through the provider, and revokes it in an `EXIT` trap.
- A content-provider call cannot launch the consent activity from the
  background on API 35; logcat reports `Background activity launch blocked`.
  The gate therefore also starts `ScreenStreamActivity` explicitly with adb and
  the same scale/port extras, which is the documented `am start` path. If the
  platform still asks for consent, the gate finds the dialog's positive button
  in a `uiautomator dump` and taps it with `adb shell input tap`; it does not
  use fixed coordinates and does not wait for a person. `start` must then prove
  `state=streaming` with a bound port, the expected frame size and at least one
  composited frame. A failed activity launch, a dump without the button, a
  dismissed dialog or a `waiting_for_grant` reply fails the run. A blocked
  background start now fails in 5 s with `reason=launch_blocked` instead of
  consuming the first-frame timeout and claiming an unanswered dialog.
- With `grant_route=dialog`, the script clears `PROJECT_MEDIA` in both UID and
  package modes before the capture starts, so a leftover grant cannot skip the
  dialog it is meant to exercise. It records the `uiautomator` dump to
  `out/emulator/window.xml`, taps the positive button, and writes the point to
  `out/emulator/dialog-tap.txt`. The start reply must then say
  `state=streaming` **and** `grant_route=dialog`; a missing or empty dump, a
  silent grant, or a tap that is not accepted fails the run even if a capture
  starts anyway. Those artifacts are uploaded after a dialog dispatch even when
  it passes. A push never selects this route.
- `start --port 0 --scale 2` is the **synchronous control reply** from #1: it
  returns only after the first composited frame, with `state=streaming` and the
  port it bound. The script reads that port; it never polls the state file or
  guesses a port.
- The installed Python client connects through `adb forward`, the screen is
  changed (`am start` Settings after the client attached), and the run asserts at
  least one frame, a protocol-2 header whose `stride * height` matches the bytes
  delivered, the expected 720x1600 scaled frame size, strictly increasing frame
  numbers and non-decreasing `timestampNs`.
- `recording` finalises the MP4, `stop` ends the capture, the file is pulled, and
  its non-zero size is checked. The job installs `ffprobe`, which must read a
  video track with at least one frame at the capture size; a local run without
  ffprobe only checks the size. The assertion is the container and the frame,
  not a byte-for-byte H.264 stream.
- Control replies, the frame log, `adb devices` and the MP4 are written under
  `out/emulator/` and uploaded when the job fails, or after a dialog dispatch
  even when it passes.

This is a **protocol and lifecycle gate**, not a MediaTek encoder or panel test.
The AVD uses a software AVC encoder and SwiftShader; it proves the provider
reply, the port announcement, the first frame after a change, the device
timestamps and the MP4 finalisation. It does **not** prove
`c2.mtk.avc.encoder`, the phone's 1440x3200 120 Hz panel, OEM power behaviour, or
output quality; the self-hosted phone remains the check for those. The same
boundary is pinned without a device by `test/test_emulator_e2e.py`: the
fail-closed preflight, the appop/dialog route parsing, the dialog-requires-a-tap
decision, the control-reply fixtures and the frame/timestamp assertions.

## Recording to a file

**Record** (or `--ez record true`) writes an H.264 MP4 next to the stream. It is
the same capture, because it has to be: a projection allows one virtual display,
and a second `createVirtualDisplay` on the same token is refused — it also
invalidates the capture, which is worth knowing before trying it. So the recorder
is fed the frames the stream has already copied and encodes them itself: the video
and the socket carry the same capture, and a picture in the file is a frame that
was also on the stream.

What that costs is the colour conversion the compositor would otherwise do, and it
is visible in the files: the encoder wants YUV, the stream is RGBA, so the
conversion runs on its own thread and drops frames the encoder cannot keep up
with. A busy screen keeps only the frames that thread got through.

The file is a **fragmented MP4**, not a flat one: the same `Fmp4` boxes the live
encoded stream uses. The init segment (`ftyp` and a `moov` carrying `mvex`) is
written when the first sample is encoded, and each fragment is a `moof` and its
`mdat`, flushed to the file as it closes. A fragment closes on a keyframe, or at
about a second, a megabyte or sixty samples when no keyframe arrives, so the file
is playable while it grows and a kill loses only the samples since the last
flush. The path, the extension, `record`/`recording`/`stop` and the frame
timeline beside it are unchanged; `recording` still waits for the last fragment
and the sidecar before it returns `recording_file`.

A still screen would otherwise have no frame to encode: the stream numbers only
frames that changed, and the file needs a first sample. So `record` seeds the
encoder with the newest composited frame the capture is holding. Starting a
recording on a still screen therefore writes a one-frame MP4, as a fragmented
file whose init segment and fragment are written as that frame is encoded. If the
capture has no composited frame at all, `record` refuses instead of naming an
empty file: `code=400`, `reason=no_composited_frame`, and `recording=-`.

That is why the file's frame *numbers* are not the stream's. It starts wherever
the capture was when recording began, so its first frame is stream frame n rather
than 0, and the dropped frames mean it holds a subset. What is exact is the time:
each frame carries the stream's own timestamp, shifted so the file starts at zero,
and `recording_from_ns` is that shift. A test that passed on a frame at `ts_ns`
looks for it at `ts_ns - recording_from_ns`.

`recording_from_ns` is only defined once the file has a frame. The `record` reply
waits briefly for the seed to be encoded, so a normal start answers the positive
device timestamp and `recording_from_ns_state=known` in that reply; if the
encoder is slower than the wait, it keeps the honest `recording_from_ns=-` with
`recording_from_ns_state=unknown`, and a later `status` fills it in. After `recording` (or `stop`) has
finalised a file with at least one frame, the reply carries its numeric
`recording_from_ns`, which is what a harness should read. The value is never `0`
for a recording that has frames. `recording_from_ns_state=none` means no
recording has run, and the historical `recording_from_ns=0` there is not a base
to subtract.

### The frame timeline beside the recording

At finalisation the recorder writes a sidecar next to the MP4:
`screen-20260101-120000.mp4` gets `screen-20260101-120000.frames.csv`. It is
written to a temporary file and renamed into place, so a reader sees either the
whole timeline or no file, and `recording`/`stop` do not return until it is
there. A recording with no frames gets no sidecar: nothing claims a timeline
that does not exist.

```csv
# screenstream frame timeline
# recording_from_ns=95999918885000
# timescale=90000
number,pts_ms,device_ns
0,0,95999918885000
1,99,96000018885000
2,3000,96000118885000
```

One row per frame the file kept, in file order. `number` is the row index (and
the frame's order in the track), `pts_ms` is its presentation time in the file
in milliseconds from zero, and `device_ns` is the same frame on the stream's
device clock. `recording_from_ns` is the first row's `device_ns` and matches the
reply; `timescale` is the MP4 video timescale, 90000, included so a consumer can
compare the sidecar with `ffprobe`'s PTS without being told what it is. The rows
are already in milliseconds and nanoseconds, so the mapping needs no timescale:

```
device_ns = recording_from_ns + pts_ms * 1e6
```

`pts_ms` is truncated from microseconds, so use the row's `device_ns` when the
answer must be exact; the formula is for a consumer that, like `ffprobe`, only
has the millisecond time.

A test that passed on a frame at `ts_ns` looks for it at `ts_ns -
recording_from_ns`, or asks the client for the nearest row:

```python
from screenstream_client import nearest_frame

frame = nearest_frame("out/recordings/screen-20260101-120000.frames.csv", ts_ns)
print(frame.number, frame.pts_ms, frame.device_ns)
```

A kill or force-stop does not write the sidecar: there is no finalisation to
write it at, and the reply that would name it never arrives. The MP4 is still a
video from its first frame, because the init segment and every fragment were
written and flushed as the run went, and a truncation in the middle of the last
fragment leaves that fragment unreadable and the earlier ones whole. The
still-screen caveat above is about frames, not the timeline.

### What was verified, and what was not

The fragmented writer is checked on the host without a phone or a codec: a Java
probe drives `Fmp4FileWriter` with a real H.264 stream from `ffmpeg`, `ffprobe`
reads all ten frames at the capture size, and `ffmpeg` decodes the file from byte
0. The same probe's output cut at the first fragment boundary and in the middle
of the second is still read by `ffprobe` (the frames in the whole fragments) and
decoded from byte 0. The box layout is also checked with synthetic samples, so
the test does not depend on which encoders the machine has. This is host
verification of the container and the writer, not of the phone: no emulator or
physical device ran this change. `build.sh` and Gradle compile the Android path
in CI, and the next `emulator-e2e.yml` run is the first capture with it.

Measured on this phone, 1440x3200: a 9 s capture wrote 66 frames to a 2.9 MB file,
`ffprobe` reads it as h264 1440x3200, 9.01 s, 66 frames, and a frame from the
middle is not black. The bitrate is ~14 Mbps at that size (about 0.12 bits per
pixel per frame at 30 fps), a keyframe every two seconds. Over a busy two-minute
`STREAM=1 VIDEO=1 samples/e2e.sh` run the compositor offered 1248 changed frames
and the file kept 390 of them (137 s, 2.8 frames a second): readable, and choppy
the way a busy screen at native size is. The conversion is where the time goes,
so half size — a quarter of the pixels, through the compositor's own `scale=2` —
is the lever. It is not a small improvement.

On the XPLORE 2 (1440x3200, Android 15), a `scale=2` (720x1600) run with the
notification shade toggled for 12 s of 24.8 s kept 77 frames (3.1 fps overall) in
3.98 MB (1.28 Mbps); between changes the frame intervals were 15-300 ms (median
99 ms, with 16 ms bursts), while a still screen still left 2-3 s gaps. The same
phone at native size, in one 9.34 s recording, kept 23 frames (2.46 fps) in
293 KB (0.25 Mbps) with intervals of 0.19-0.51 s. `screenrecord` from the same
phone is the reference the current e2e uses: 419.7 s, 8537 frames (20.3 fps),
59.9 MB (1.14 Mbps).

| capture | run | frames | size | notes |
|---|---|---|---|---|
| native 1440x3200 | 9.34 s | 23 (2.46 fps) | 293 KB, 0.25 Mbps | one existing recording; intervals 0.19-0.51 s |
| `scale=2`, 720x1600 | 24.8 s (12 s of shade toggles) | 77 (3.1 fps overall) | 3.98 MB, 1.28 Mbps | during changes the intervals were 15-300 ms (median 99 ms, 16 ms bursts); 2-3 s gaps while still |
| `screenrecord` (current e2e) | 419.7 s | 8537 (20.3 fps) | 59.9 MB, 1.14 Mbps | same phone, reference for the comparison |

The method: one phone, the XPLORE 2 at 1440x3200 on Android 15, started with
`--scale 2`; the shade toggled for the middle of the run; `ffprobe` on the pulled
MP4 for the frame count, duration and PTS. These are **single runs, not a
benchmark**: they say which lever matters, not what a particular run will get.

```bash
# On the phone: a half-size run with the shade toggled for 12 s.
python3 client/control.py start --port 0 --encoded-port 0 --scale 2
python3 client/control.py record
for i in $(seq 6); do
    adb shell cmd statusbar expand-notifications; sleep 1
    adb shell cmd statusbar collapse; sleep 1
done
python3 client/control.py recording
adb pull "/sdcard/Android/data/io.github.mbanucu.screenstream.app/files/recordings/." out/recordings/

# On the host: frames, duration and size; add frame=pts_time for the intervals.
ffprobe -v error -select_streams v:0 -count_frames \
    -show_entries stream=nb_read_frames,width,height:format=duration,size \
    -of default=nw=1 out/recordings/<name>.mp4
```

So `scale=2` is what keeps the recorder near the screen's changes at half
resolution — down to 16 ms between frames while the screen is repainting — and it
is the setting to use for a harness that needs frames near an event. The remaining
caveat is frames: a still screen still has multi-second gaps, because the
still-screen fix ([#27](https://github.com/MBanucu/screenstream/issues/27),
merged) seeds the first frame so the MP4 is never empty but does not make a still
screen produce frames. The recording itself is a fragmented MP4 now, so a killed
run stays playable
([#28](https://github.com/MBanucu/screenstream/issues/28), this change).

## Watching it live: the encoded stream

The raw socket is the display itself: at 1440x3200 a changed frame is 18 MB, which
is right for a machine on the far end of a cable and useless for anything else. So
there is a second port, **7101**, carrying the same frames as **H.264 in a
fragmented MP4** — a hundredth of a percent of the bytes, with the screen's own
variable frame rate kept because the encoder is fed the frames' timestamps.

```bash
adb shell am start -n io.github.mbanucu.screenstream.app/io.github.mbanucu.screenstream.ScreenStreamActivity
python3 client/fmp4.py --seconds 10 --out out/live.mp4     # 127.0.0.1:7101
# or, once installed: screenstream-fmp4 --seconds 10 --out out/live.mp4
ffplay out/live.mp4
```

From a machine other than the phone, forward the port to a free local one, for the
same reason as above: `adb forward tcp:7201 tcp:7101`.

- **One encoder, two consumers.** A viewer and the recording are fed by the same
  `MediaCodec` instance, so they cannot show different pictures — the file and the
  stream are the same capture. With no recording running, an encoder is started for
  the viewers, and it stops when the last one leaves: `encoder=-` in the status file
  is what nobody watching looks like.
- **A fragment is playable as it arrives.** A flat MP4 only becomes readable when
  its index is written at the end, which is why an archive used to be unavailable
  until `recording`. Here the index (`moov` + `mvex`) is in the init segment and
  every `moof` carries its own; `ffprobe`, VLC and `ffplay` read the file as it
  grows. The recording file uses the same fragmentation, so a killed run is
  playable too.
- **A viewer gets a keyframe.** Attaching requests a sync frame from the encoder and
  the viewer's fragments start there, instead of waiting up to the two-second
  interval. Fragments also close after a second, so a quiet screen does not hold
  the last pictures back.
- **The init segment says when the track's zero was.** A track's times count from its
  first frame, which leaves a captured stream unable to say when that was. The init
  segment therefore carries the device clock's reading for it in a private
  `udta`/`uuid` box, and `client/fmp4.py` prints it as `base_ns`: a frame's device
  time is then `base_ns + pts * 1000`, the same clock the raw stream's frame headers
  use. Readers that do not know the UUID step over the box by size, so `ffprobe`,
  VLC and `ffplay` are unaffected.
- **The encoder is the phone's hardware one** where there is one:
  `c2.mtk.avc.encoder` on this device (H.264, up to 3840x2176). There is no hardware
  VP8 or VP9 here — `c2.android.vp8.encoder` is a software component capped at
  2048x2048 — which is why the encoded side is H.264 and not WebM.

Measured on this phone, 1440x3200: a 10 s capture of scrolling came to 1.0 MB in 36
frames (about 0.8 Mbps), a 12 s capture of the notification shade opening and
closing came to 9.2 MB (about 6 Mbps) because large areas repainted every frame,
and both decode to real screenshots. That is the range to plan for: tens of
kilobytes a second on a quiet screen, a few megabits on a busy one, against 155 MB/s
for the raw socket.

## Twitch, and what streaming still needs

Recording is the video half of an RTMP publish, and nothing more than that: there
is no RTMP client here. Streaming to Twitch means:

1. **FLV muxing of the tags this encoder already produces.** `MediaMuxer` cannot
   write FLV, so the output would go to a small tag writer instead: an FLV header,
   then one video tag per access unit with its timestamp. That part is a few
   hundred lines and testable offline by writing a file and playing it.
2. **An RTMP client.** Handshake (C0/C1/C2), `connect`/`createStream`/`publish`
   over AMF0, then chunked audio and video messages on a socket. That is the part
   that is genuinely new, and the part that needs a real stream key to verify
   against Twitch's ingest — not something to ship untested.
3. **An audio track.** Twitch's ingest expects AAC audio alongside H.264 video;
   video-only streams are rejected. On Android that means `AudioPlaybackCapture`
   (API 29+) for the device's sound or the microphone, encoded with `MediaCodec`
   AAC and interleaved with the video tags.

The design already fits: the recorder's drain loop is where the encoded access
units appear, so a second sink (an RTMP writer instead of `MediaMuxer`) can be fed
from the same place without touching the capture.

## Consent

Capturing the display is not a permission an app can hold: the system asks every
time. Three ways to answer it, in decreasing order of honesty:

1. **A person taps "Start now".** What the app does by default.
2. **An accessibility service clicks it.** `ScreenStream.setDialogClicker(runnable)`
   — how the app this was extracted from accepts the dialog, the same interaction a
   screen-reader user performs.
3. **An app-op, opted into per run.** `adb shell appops set --uid <package>
   PROJECT_MEDIA allow` makes the system answer without a dialog. The `--uid`
   is required because project_media is a security app-op, checked by UID rather
   than by package. Verified here with accessibility off. It is not a documented
   third-party API, and it is persistent: an app with it can start capturing
   after any cold start with no user involvement. The headless recipe above sets
   it immediately before a run and resets it with `appops set --uid <package>
   PROJECT_MEDIA default` afterwards;
   the app never sets it and installs with no grant. `grant` reports whether it is
   in force and `status` reports `grant=yes|no|unknown`, so a harness can refuse to
   record blind. A standing grant is fine for a test phone, wrong for anything
   shipped: while it is set, anything able to start the activity can capture the
   screen with no tap and no visible consent.

The UI stream has a second, separate consent. Its accessibility service is also
declared and off by default, and enabling it is a **standing grant**: while it is
on, it reads every window's text with no prompt, not just the app's. The pixel
capture's per-session dialog does not cover it, and the two are independent. The
contract — what it sees, what is redacted, and how to restore the phone — is in
[ui-stream.md](ui-stream.md).

## See also

[README](../README.md) · [client](client.md) · [app](app.md) · [library](library.md) · [control surface](control-surface.md) · [release](release.md) · [Termux build](termux-build.md) · [limits](limits.md)
