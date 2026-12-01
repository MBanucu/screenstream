# The UI stream: consent, redaction and the protocol

The pixel stream is the display; the UI stream is the same screen as the
accessibility tree, plus the events that changed it. It is served on
**127.0.0.1:7102** while the app's accessibility service is enabled, in three
snapshot encodings and one event record.

This page is the contract: what enabling the service exposes, what is redacted,
who can read the port, and the bytes a consumer parses. The commands that drive
it are in [app.md](app.md); the Python client is in [client.md](client.md); the
library API is in [library.md](library.md).

The service is **declared and disabled**. A default install captures pixels and
answers control calls exactly as before; nothing on this page is on until a
person turns it on.

## Consent and scope

### Declared, never enabled

The `AccessibilityService` is in the app's manifest with
`android:permission="android.permission.BIND_ACCESSIBILITY_SERVICE"`, and its
XML asks for `typeAllMask`, `flagReportViewIds`,
`flagRetrieveInteractiveWindows`, `canRetrieveWindowContent` and
`canPerformGestures`. Android does not bind it until a person enables it in the
system's accessibility settings.

No install, `start`, `record`, `ui`, `ui_start` or other control call enables
it. With it off:

- `ui_status` answers `ui=off`;
- `ui` answers `state=failed`, `why=accessibility off` and writes no file;
- `ui_start` answers the same and binds no port;
- pixel capture, recording, the control replies and the permissions are
  exactly today's.

The app has no switch for it. Its launcher has a **UI stream (accessibility)**
row that shows `off`, or `on (test phone only; see the docs)` once the system
has bound the service, and a button that opens
`Settings.ACTION_ACCESSIBILITY_SETTINGS`; the button lands on the system's
screen and cannot enable anything. Enabling is the system's own screen:
**Settings → Accessibility → Screen stream UI → Use service**, or the adb recipe
below.

### A standing grant, not per-session consent

While the service is enabled, it can read every window's text: the app in front,
its dialogs, other apps, the keyboard, and the system surfaces the framework
exposes. There is **no prompt** for this. The grant stands until a person turns
the service off or uninstalls the app, and it reads the screen whether or not a
capture is running.

That is different from the pixel stream on purpose. MediaProjection consent is a
per-session question the system asks every time, and the grant dies with the
capture. Accessibility is a standing OS grant made for assistive technology, and
the platform does not ask it again for each read. The two are independent: the
UI stream needs no projection grant, and enabling accessibility does not start
the pixel capture.

Treat an enabled service as a **test-phone** state, not something to ship
enabled. On a phone someone else uses, the setting is visible in accessibility
settings and should be off.

### Enable and restore with adb

The component is
`io.github.mbanucu.screenstream.app/io.github.mbanucu.screenstream.ui.UiService`.

On Android 13+ a sideloaded app is under **restricted settings**, and the
framework accepts the `settings put` below but silently drops it: the setting
still reads `null` and `ui_status` stays `ui=off`. Allow the app-op first, and
put it back afterwards:

```bash
adb shell appops set io.github.mbanucu.screenstream.app \
  ACCESS_RESTRICTED_SETTINGS allow
adb shell appops set --uid io.github.mbanucu.screenstream.app \
  ACCESS_RESTRICTED_SETTINGS allow
```

The Python client does this itself when `ui_record` is on (API 33+) and records
both previous modes under `restore.restricted`; the recipe below is for a
manual run. Read the two settings first, keep what they printed, and put the
same values back at the end:

```bash
PKG=io.github.mbanucu.screenstream.app
SERVICE="$PKG/io.github.mbanucu.screenstream.ui.UiService"

# 1. Keep the phone's current values. "null" means the setting has no value.
before_services=$(adb shell settings get secure enabled_accessibility_services | tr -d '\r')
before_enabled=$(adb shell settings get secure accessibility_enabled | tr -d '\r')
printf 'services=%s enabled=%s\n' "$before_services" "$before_enabled"

# 2. Turn the UI stream on. Keep any services already in the list.
if [ "$before_services" = "null" ]; then
  adb shell settings put secure enabled_accessibility_services "$SERVICE"
else
  adb shell settings put secure enabled_accessibility_services "$before_services:$SERVICE"
fi
adb shell settings put secure accessibility_enabled 1

# 3. Put the phone back exactly as step 1 found it.
if [ "$before_services" = "null" ]; then
  adb shell settings delete secure enabled_accessibility_services
else
  adb shell settings put secure enabled_accessibility_services "$before_services"
fi
if [ "$before_enabled" = "null" ]; then
  adb shell settings delete secure accessibility_enabled
else
  adb shell settings put secure accessibility_enabled "$before_enabled"
fi
```

`settings put secure accessibility_enabled 1` is what the settings screen writes
when the toggle goes on; the component list is what tells Android which service
to bind. `ui_status` answers `ui=on` once the system has bound it (and `ui=off`
until then). Uninstalling the app also removes its component from
`enabled_accessibility_services`; a reinstall declares it again, disabled.

### After a reboot

The grant is a secure setting, so on stock Android it survives a reboot and the
system binds the service again at boot: `ui_status` can answer `ui=on` without
anyone touching the phone. The **stream does not**: the 7102 listener is started
by `ui_start` and is not persisted, so run it again after a boot. Some OEM builds
clear accessibility services on boot; if `ui_status` says `ui=off`, enable it
again with the settings screen or the recipe above.

### What it cannot see

- **Secure windows.** A window with `FLAG_SECURE` (banking apps, DRM video, some
  password managers and system dialogs) withholds its content. The pixels are
  blank in a capture too, and the tree has no readable nodes.
- **Some games and video surfaces.** A `SurfaceView` or GL surface draws pixels,
  not text; the accessibility tree may hold only its container.
- **Anything accessibility withholds.** A view marked not important for
  accessibility, a custom-drawn canvas, or web content the WebView does not
  expose has no node. The tree is what the framework reports, not OCR.
- **Password characters.** The node exists and is flagged; its text and
  description are empty. See the redaction rule below.

## Redaction

A node with `isPassword()` keeps `password="true"` and has **empty `text` and
`desc`** everywhere:

- in the model, before any encoder runs;
- in `xml` (`text=""`, `content-desc=""`);
- in `json` (`"text":""`, `"desc":""`);
- in `text` (the node contributes no line);
- in a socket message and in a recorded file, because those are the same bytes.

The flag stays so a consumer knows a field is there and can avoid typing into it
or reporting it as missing. The rule is not configurable: there is no extra, no
format and no library call that turns it off. The accessibility event record
carries no view text at all, so it needs no redaction pass.

**Nothing else is redacted.** Every other node's text and description are
reported as the framework gives them, including the app's own screen, another
app's screen, and a system dialog. `scope=all` is the deliberate way to ask for
other packages' windows, such as the projection permission dialog; a consumer
that asks for it should say why in its own logs. The status bar, navigation bar
and notification shade are `TYPE_SYSTEM` windows and are not included by the
control surface (the library's `UI.snapshot(window, true)` can include them).

Snapshots do not go to logcat, a crash report or the network. The app logs fixed
messages and, for a failing subscriber, only the exception's class name; it has
no analytics or crash upload. A tree reaches disk only when `ui` writes a file or
`ui_record` is on, and reaches a socket only when a client attaches to 7102. A
bug report should carry `index.csv` and a redacted dump, never a raw dump of a
password screen.

## Gestures

The same service that reads the tree can drive the phone. It dispatches a
gesture through `AccessibilityService.dispatchGesture`, which is a **further
capability of the same grant**: it is live only while the UI service is enabled,
and enabling it is still the system's settings screen or the adb recipe above,
never a control call. With the service off, `ui_tap`, `ui_swipe` and
`ui_sequence` answer `result=2` with `why=accessibility off` and dispatch
nothing; they never turn the service on. The projection grant is not involved.

The methods are `ui_tap`, `ui_swipe` and `ui_sequence` — one gesture, one
gesture with a duration, or a whole script in one call. The script is the capture
app's `Sequence` grammar, so a harness port is mechanical. Instructions are
separated by `;`, a value with a space is quoted, and the whole script is one
`--extra script:s:"..."` (or the positional `arg`).

| instruction | what it does |
|---|---|
| `tap x y` | a tap at a screen point, pressed for 50 ms |
| `tap-id ID` | the centre of the first node whose resource id ends in `ID`, waiting 5000 ms |
| `tap-id ID ms` | the same with an explicit wait |
| `tap-text TEXT` | the centre of the first node with exactly that text, once its place has held still for two looks; waits 5000 ms |
| `tap-text TEXT ms` | the same with an explicit wait |
| `swipe x1 y1 x2 y2 ms` | a straight drag; `ms` defaults to 200 and is at most 5000 |
| `text VALUE` | `ACTION_SET_TEXT` into the field that has the input focus, replacing its value |
| `back`, `home` | the platform's global action |
| `wait SELECTOR [ms]` | until the screen holds a node matching the selector; defaults to 3000 ms |
| `wait-gone SELECTOR [ms]` | until it no longer holds one |
| `wait-change [ms]` | until the next accessibility event, or the timeout |
| `wait-quiet ms [timeout]` | until the screen has said nothing for `ms`, measured from now |
| `expect SELECTOR` | now, or the step fails |
| `expect-gone SELECTOR` | the node must be absent now, or the step fails |

A selector is one or more matchers that must all hold on the **same** node:
`id=NAME` (the last part of a resource id, or the full id), `text=VALUE`,
`contains=VALUE` (a substring of the text or the content description),
`desc=VALUE`, `class=VALUE`, and `xml=FRAGMENT` (a fragment of the node's line as
the XML rendering writes it). Terms are space-separated, so a selector is quoted
as one argument: `wait "id=card_name text=hotel" 3000`. The selector operators
`scroll-top`, `scroll-to`, `tap-scroll` and `read` from the capture app are
**not** implemented; a script that uses one is refused with the instruction
reported in `step` and `no instruction called ...` in `why`, before any gesture
runs. `keyboard-off` is not implemented either; `back` is the action the
platform gives when the keyboard consumes it.

Three matchers are read from the modelled tree rather than the raw dump the
capture app searches: `contains=` looks at the node's text or content
description, not at every attribute, and `xml=` matches a fragment of the node's
line as this app's XML rendering writes it. `text=`, `desc=` and `class=` compare
those fields exactly. The reference's `stroke()` retries a refused dispatch up to
ten times and treats a missing callback as success; this implementation does
neither, because a retry after an unknown outcome is a second tap and a silent
gesture is reported as a timeout.

The safety rules are part of the method, not advice:

- **Serialised.** One gesture is in flight at a time, for the whole process. The
  next waits for the platform's `GestureResultCallback`, because two strokes at
  once are one multi-touch gesture. A second gesture call — `ui_sequence`,
  `ui_tap` or `ui_swipe` — while one is running is refused with `result=2` and
  `why=a sequence is already running`, never interleaved.
- **Bounded, never retried.** A gesture has its duration plus 2000 ms to finish.
  A silent one is reported as `gesture timeout after N ms`, and it is not
  dispatched again: a retry after an unknown outcome is a second tap.
- **Inside the screen.** A point outside the snapshot's `screen` bounds, or a
  node whose centre is outside them, fails the instruction with the point and
  the bounds. Coordinates are never clamped.
- **Parsed first.** The whole script is parsed before the first instruction, so a
  typo at step 7 leaves steps 1–6 undone.
- **Reads do not publish.** A wait polls the tree about every 100 ms, or as soon
  as an event arrives, without a new revision; the one read at the end, or at the
  failure, does publish, and its `revision` is what the reply carries.

A reply always carries the result code and the fields below. `result` is the
capture app's: `0` for the end of the script, `1` for a failed instruction, `2`
for a script that could not be read, a sequence already running, or the service
being off. A failed instruction names its 1-based `step`, its `instruction` as
written, a one-line `why`, and the `revision` and `device_ns` of the snapshot
read at the failure. A refused script reports the instruction the parser
rejected in `step` and the whole script's instruction count in `steps` (nothing
was dispatched), with the parser's sentence in `why` and `revision`/`device_ns`
at 0. On success those instruction fields are empty and the revision is the
screen after the last step.

| field | meaning |
|---|---|
| `result` | `0` done, `1` a step failed, `2` refused |
| `state` | `ok` or `failed` |
| `step` | the instruction that stopped the run or was rejected, 1-based; `0` on success |
| `steps` | how many instructions were attempted, or for a refused script how many it holds |
| `instruction` | that instruction as written; empty on success |
| `why` | why it stopped or was refused; empty on success |
| `revision`, `device_ns` | the snapshot read at the end or at the failure; `0` for a refusal |

Every instruction is stamped on the snapshot clock (`device_ns`, from
`elapsedRealtimeNanos`) and appended to `actions.jsonl` in the UI directory as
one JSON object with exactly `start_ns`, `end_ns`, `kind` and `detail`. `kind` is
the verb (`tap`, `swipe`, `text`, `back`, `home`, `wait`, `wait-gone`,
`wait-change`, `wait-quiet`, `expect`, `expect-gone`, `tap-id`, `tap-text`);
`detail` is the instruction as written, with ` — failed` appended when it stopped
the run. The active recorder's writer thread appends and flushes one line at a
time, so a sequence never waits for the disk; with no recording open the control
thread appends the same line directly. The file is separate from `index.csv` and
`events.ndjson`, and a row joins to them by `start_ns`/`end_ns` against
`device_ns`.

The UI port does **not** carry a fifth message kind. Its four kinds and 44-byte
header are unchanged, so an old consumer keeps working; a gesture's result is
the control reply above, and the per-instruction record is `actions.jsonl`. A
future result stream would be a new flag bit under the version policy above,
not a reinterpretation of a snapshot or an event.

## Transport and trust

The UI port binds `127.0.0.1` only, with no authentication beyond the bind,
exactly like the pixel ports. **Any app on the phone that can open a local socket
can read the stream** while it runs, and the accessibility service can read every
app's text while it is enabled. This is a test-phone contract, not a multi-user
one.

The control methods keep the existing caller gate: root, system, shell and the
app itself, or the control token where one is configured. `ui` and `ui_start` do
not widen who may call them, and the UI port does not check callers at all any
more than 7100 does. The projection dialog's per-session consent is not part of
this path.

Nothing is persisted without `ui_record`, and nothing is uploaded. `ui_start`
serves memory; `ui` writes one file when asked; `ui_record` appends snapshots and
events to `Android/data/<package>/files/ui/` until stopped or until the byte
ceiling.

## The protocol

One message is a **44-byte big-endian header** and a UTF-8 payload, then the next
header. There is no delimiter and no length prefix before the magic. A consumer
reads 44 bytes, reads `payload length` bytes, and repeats.

### The four message kinds

| flags | format | payload | meaning |
|---|---|---|---|
| `1` | `0` | XML document | a snapshot in `xml` |
| `1` | `1` | JSON object | a snapshot in `json` |
| `1` | `2` | UTF-8 text | a snapshot in `text` |
| `2` | `3` | one JSON line | an accessibility event |

A snapshot payload is byte for byte what `ui` writes for that format, so a file
and a socket message are the same bytes. An event payload is byte for byte the
line `ui_events` returns and `events.ndjson` stores.

### The header

Offsets are bytes from the start of the frame. Integers are big-endian; `u16`,
`u32` and `u64` are unsigned.

| offset | size | type | field |
|---|---|---|---|
| 0 | 4 | bytes | `magic` = `SSUI` |
| 4 | 2 | u16 | `version` = `1` |
| 6 | 2 | u16 | `flags`: bit 0 snapshot, bit 1 event |
| 8 | 8 | u64 | `device_ns`: elapsed realtime at the read, or event receipt |
| 16 | 8 | u64 | `event_time_ms`: the latest event's uptime, or the read's; `0` before any event |
| 24 | 8 | u64 | `revision`: monotonic snapshot number, `0` when an event caused none |
| 32 | 4 | u32 | `format`: `0` xml, `1` json, `2` text, `3` event-json |
| 36 | 4 | u32 | `type`: the `AccessibilityEvent` type, `0` for a snapshot |
| 40 | 4 | u32 | `payload_length` in bytes |
| 44 | ... | bytes | `payload` |

A snapshot message has `flags=1`, `type=0` and the chosen `format`; its
`revision` and `device_ns` are the snapshot's. An event message has `flags=2`,
`format=3`, the event's `type` and `event_time_ms`; its `revision` is the
snapshot the event caused, or `0` when the burst was coalesced. `payload_length`
is the only thing that bounds a payload: the client refuses more than 64 MiB
before allocating.

### Version policy

`version` is a major version. This build writes `1` and refuses anything else
before reading fields that may have moved; the Python client raises
`UiProtocolError` naming both versions, and the Java reader throws a `BadFrame`
with a sentence. A new field is a version 2 header, never a reinterpretation of
version 1.

A reader **skips an unknown flag bit it can ignore**: it consumes the whole
frame (header plus the stated payload) and reads the next one, so a newer server
can add a message kind without breaking an old consumer. A frame with both the
snapshot and event bits, or with neither, is a protocol error.

### Attach and fan-out

On attach the server sends the current snapshot first, then every newer
revision; it does not replay older events unless `ui_start` was given
`history:i:N`. If more than one format is configured, one message per format is
sent for each revision, all with the same `revision`; a client reads the format
it asked for and skips the others.

The tree is read and encoded once per revision and the bytes are copied to every
subscriber. A subscriber that falls behind loses the middle, never the newest
snapshot: its snapshot mailbox keeps only the latest revision, its event queue is
bounded and drops the oldest, and a socket that makes no write progress for
about two seconds is disconnected. The accessibility worker only enqueues.

### The JSON tree

The envelope is one object:

| key | type | meaning |
|---|---|---|
| `v` | int | payload version, `1` |
| `device_ns` | int | elapsed realtime at the read |
| `event_time_ms` | int | the latest event's uptime, or the read's |
| `revision` | int | the snapshot's revision |
| `format` | string | `json` |
| `screen` | `[int, int]` | `[width, height]` |
| `rotation` | int | `0`, `90`, `180` or `270` as `0`..`3` |
| `package` | string | the foreground package, or `""` |
| `window` | string | `app` or `all` |
| `root` | object or null | the tree |

Every node object has exactly these keys, in this order:

`id`, `class`, `package`, `text`, `desc`, `bounds`, `password`, `checkable`,
`checked`, `clickable`, `long_clickable`, `scrollable`, `focusable`, `enabled`,
`selected`, `focused`, `editable`, `children`.

`bounds` is four integers `[left, top, right, bottom]`; `children` is an array in
document order. Flags are JSON booleans. `v` is part of the payload so adding a
key is additive for a reader that ignores what it does not know.

### The XML document

The `xml` rendering is the `uiautomator` schema the existing consumers parse.
The document starts with the XML declaration and a `<hierarchy rotation="N">`
element, then one `<node>` tree.

`<hierarchy>` has `rotation`; each `<node>` has `index` (its position among its
siblings), `text`, `resource-id`, `class`, `package`, `content-desc`,
`checkable`, `checked`, `clickable`, `enabled`, `focusable`, `focused`,
`scrollable`, `long-clickable`, `password`, `selected` and `bounds` as
`[left,top][right,bottom]`. `&`, `<`, `>`, `"`, `'` and literal newlines/tabs are
escaped, so a value reads back exactly.

XML has no envelope: `device_ns` and `revision` are in the header, in the `ui`
reply, and in `index.csv`. All renderings of one revision describe the same
tree.

### The text rendering

One line per node in document order: the node's `text`, or its `desc` when the
text is blank. A node with neither contributes nothing. There is no indentation,
no structure and no punctuation; an embedded newline becomes a space. This is
for reading, grepping and an LLM prompt, not for reconstructing the tree. A
password node has neither text nor description, so it contributes no line.

### The event record

One event is one JSON object, no trailing newline on the wire and one line with
`\n` in `events.ndjson`:

| key | type | meaning |
|---|---|---|
| `v` | int | record version, `1` |
| `n` | int | monotonic event number, newest larger |
| `device_ns` | int | elapsed realtime when the callback ran |
| `event_time_ms` | int | the event's `eventTime`, in `uptimeMillis` |
| `type` | int | the platform's event type, such as `32` |
| `type_name` | string | the platform's name, such as `TYPE_WINDOW_STATE_CHANGED` |
| `package` | string | the package that sent the event |
| `class` | string | the event's class, never a node's text |
| `content_change_types` | array of strings | named content-change bits |
| `window_id` | int | the accessibility window id, or `-1` |
| `snapshot` | int or null | the revision the event caused, or `null` when coalesced |

An event record holds no view text or password content.

## The clock

Two clocks are in every message, and they are not interchangeable.

- **`device_ns`** is `SystemClock.elapsedRealtimeNanos()`: nanoseconds since
  boot, **including deep sleep**. It is the clock `Image.getTimestamp()` uses,
  so a snapshot and a frame with the same `device_ns` are the same moment.
- **`event_time_ms`** is `AccessibilityEvent.getEventTime()` in
  `uptimeMillis`: milliseconds since boot, **excluding deep sleep**. For a
  snapshot it is the latest event's uptime, or the read's own uptime when the
  read was requested; it is `0` before the service has seen an event.

They differ by the deep sleep between boot and the read:

```
device_ns ≈ event_time_ms × 1_000_000 + deep_sleep_ns
```

Use the snapshot's `device_ns` to find a frame. Never use `event_time_ms` for
that, and do not subtract one from the other as if the difference were a
constant. `event_time_ms` orders events on the framework's clock; `device_ns`
places them, and the snapshots they caused, next to the pixels.

## Worked examples

The examples below are one snapshot per format and one event, from a phone with
the service enabled. They are the encoder's output; the JSON is shown
pretty-printed for reading, and the encoder writes the same object on one line.

### Reading one

The one-shot method writes one file and replies with its path, `revision`,
`device_ns` and `bytes`; the format picks the extension:

```bash
AUTH=content://io.github.mbanucu.screenstream.control
PKG=io.github.mbanucu.screenstream.app

# xml (the default), json or text, then pull it.
adb shell content call --uri $AUTH --method ui --extra format:s:xml
adb pull "/sdcard/Android/data/$PKG/files/ui/snapshot.xml" out/snapshot.xml

adb shell content call --uri $AUTH --method ui --extra format:s:json
adb pull "/sdcard/Android/data/$PKG/files/ui/snapshot.json" out/snapshot.json

adb shell content call --uri $AUTH --method ui --extra format:s:text
adb pull "/sdcard/Android/data/$PKG/files/ui/snapshot.txt" out/snapshot.txt

# scope=all asks for another package's window, such as the dialog below.
adb shell content call --uri $AUTH --method ui --extra format:s:json --extra scope:s:all

# The live stream, and its stop.
adb shell content call --uri $AUTH --method ui_start --extra port:i:7102
adb shell content call --uri $AUTH --method ui_stop
```

### A frame, field by field

The JSON example that follows is 1622 payload bytes, revision 42, in `scope=all`.
Its header is:

| field | value |
|---|---|
| `magic` | `SSUI` |
| `version` | `1` |
| `flags` | `1` (snapshot) |
| `device_ns` | `97123500000000` |
| `event_time_ms` | `97123500` |
| `revision` | `42` |
| `format` | `1` (json) |
| `type` | `0` |
| `payload_length` | `1622` |

### `xml`, with a password node

`ui --extra format:s:xml` writes this file; a socket snapshot with `format=0`
carries the same bytes. The password field keeps `password="true"` and has an
empty `text` and `content-desc`.

```xml
<?xml version='1.0' encoding='UTF-8' standalone='yes' ?><hierarchy rotation="0">
  <node index="0" text="" resource-id="" class="android.widget.FrameLayout" package="org.example" content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[0,0][1080,2400]">
  <node index="0" text="Sign in to example" resource-id="org.example:id/title" class="android.widget.TextView" package="org.example" content-desc="" checkable="false" checked="false" clickable="false" enabled="true" focusable="false" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[40,100][1040,180]" />
  <node index="1" text="" resource-id="org.example:id/password" class="android.widget.EditText" package="org.example" content-desc="" checkable="false" checked="false" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" long-clickable="false" password="true" selected="false" bounds="[40,220][1040,300]" />
  <node index="2" text="Continue" resource-id="org.example:id/button" class="android.widget.Button" package="org.example" content-desc="Continue button" checkable="false" checked="false" clickable="true" enabled="true" focusable="true" focused="false" scrollable="false" long-clickable="false" password="false" selected="false" bounds="[340,340][740,420]" />
  </node>
</hierarchy>
```

### `json`, a system dialog in `scope=all`

This is the projection permission dialog, an activity window of
`com.android.systemui`; `scope=all` includes it. The status bar and navigation
bar are `TYPE_SYSTEM` and are not in it. The same tree over the socket has
`flags=1`, `format=1`, `revision=42`. In the XML example's app screen the
password node appears in this encoding with `"text": ""`, `"desc": ""`,
`"password": true` and `"children": []`.

```json
{
  "v": 1,
  "device_ns": 97123500000000,
  "event_time_ms": 97123500,
  "revision": 42,
  "format": "json",
  "screen": [1080, 2400],
  "rotation": 0,
  "package": "com.android.systemui",
  "window": "all",
  "root": {
    "id": "",
    "class": "android.widget.FrameLayout",
    "package": "com.android.systemui",
    "text": "",
    "desc": "",
    "bounds": [0, 0, 1080, 2400],
    "password": false,
    "checkable": false,
    "checked": false,
    "clickable": false,
    "long_clickable": false,
    "scrollable": false,
    "focusable": false,
    "enabled": true,
    "selected": false,
    "focused": false,
    "editable": false,
    "children": [
      {
        "id": "com.android.systemui:id/title",
        "class": "android.widget.TextView",
        "package": "com.android.systemui",
        "text": "Allow Screen stream to start capturing?",
        "desc": "",
        "bounds": [80, 980, 1000, 1060],
        "password": false,
        "checkable": false,
        "checked": false,
        "clickable": false,
        "long_clickable": false,
        "scrollable": false,
        "focusable": false,
        "enabled": true,
        "selected": false,
        "focused": false,
        "editable": false,
        "children": []
      },
      {
        "id": "android:id/button1",
        "class": "android.widget.Button",
        "package": "com.android.systemui",
        "text": "Start now",
        "desc": "",
        "bounds": [80, 1100, 500, 1180],
        "password": false,
        "checkable": false,
        "checked": false,
        "clickable": true,
        "long_clickable": false,
        "scrollable": false,
        "focusable": true,
        "enabled": true,
        "selected": false,
        "focused": false,
        "editable": false,
        "children": []
      },
      {
        "id": "android:id/button2",
        "class": "android.widget.Button",
        "package": "com.android.systemui",
        "text": "Cancel",
        "desc": "",
        "bounds": [580, 1100, 1000, 1180],
        "password": false,
        "checkable": false,
        "checked": false,
        "clickable": true,
        "long_clickable": false,
        "scrollable": false,
        "focusable": true,
        "enabled": true,
        "selected": false,
        "focused": false,
        "editable": false,
        "children": []
      }
    ]
  }
}
```

### `text`, with the password line omitted

The same app screen as the XML example, rendered by `ui --extra
format:s:text`. The title and the button contribute a line; the password node
contributes none, and the root has no label.

```text
Sign in to example
Continue
```

### An event

One line of `events.ndjson`, or the payload of a socket message with `flags=2`,
`format=3`, `type=32` and `revision=42`:

```jsonl
{"v":1,"n":42,"device_ns":97123500000100,"event_time_ms":97123501,"type":32,"type_name":"TYPE_WINDOW_STATE_CHANGED","package":"com.android.systemui","class":"com.android.systemui.media.MediaProjectionPermissionActivity","content_change_types":[],"window_id":7,"snapshot":42}
```

## Consumers, migration and limits

### The `capture/` consumer

The proxy harness's `capture/` dumper is the reference consumer, and the `xml`
format is a **drop-in** for it. It reads these node attributes, all of which are
unchanged:

| field | XML attribute |
|---|---|
| text | `text` |
| resource id | `resource-id` |
| bounds | `bounds` as `[l,t][r,b]` |
| package | `package` |
| class | `class` |
| password | `password` |

The `hierarchy`/`node` shape, the `index` per sibling and the bounds spelling
are `uiautomator`'s, so a check written against `uiautomator dump` parses this
without changes. What is different is where the bytes come from: `ui` writes one
file to the app's external files directory for `adb pull`, the live stream frames
the same bytes with the header above, and the recording's `index.csv` is
`n,device_ns,wall_ms,revision,trigger,bytes,format` — the harness's
`n,device_ns,wall_ms,trigger` columns with `revision`, `bytes` and `format`
beside them. A reader that keys on the header ignores the extra columns.

### Limits

- **Frames are the display; the tree is accessibility.** A frame shows what was
  drawn, including a secure window's black rectangle; the tree shows what the
  framework exposes, including text that a picture cannot give you. Neither is
  the other.
- **Off by default.** A default install has no accessibility grant and no 7102
  listener. See [limits.md](limits.md) for the list.
- **One service, one port.** The app ships a single accessibility service and
  serves one UI stream on one loopback port; a second `ui_start` returns the
  running one instead of binding another.
- **A secure window is blank twice.** `FLAG_SECURE` withholds the tree and the
  pixels, so neither stream can show it.

## See also

[README](../README.md) · [app](app.md) · [client](client.md) · [library](library.md) · [control surface](control-surface.md) · [limits](limits.md)
