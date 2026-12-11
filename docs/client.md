# The Python client

`screenstream-client` is the reference consumer of the wire format: it connects
to the raw port, reads frames, and can save them as PNG or a fragmented MP4. This
page is for someone driving a capture from Python, on a build machine or on the
phone itself.

The [front page](../README.md) has the one-line install and the project's
properties; [the app](app.md) is what produces the stream, and
[the library](library.md) is the Android side.

## The wire format

Every frame is a 40-byte big-endian header, then its pixels:

```
magic "RAW2"   4 bytes
major          u16   protocol major version, 2 today
minor          u16   protocol minor version
width          u32
height         u32
row stride     u32   bytes per row in the payload, padding included
format         u32   1 = RGBA_8888, 4 bytes per pixel
frame number   u64   changed frames since the capture began
timestamp      u64   nanoseconds, the device's elapsed clock
```

The **major version is the compatibility rule**: a 2.x stream keeps this
layout, and a client refuses another major with a sentence that names both
versions, before it reads fields that may have moved. Protocol 1 was the
36-byte `RAW1` header an app built before the version served; the Python client
still accepts it, and new streams are always `RAW2`. The state file carries the
same version as `protocol=2.0`.

Three properties are deliberate, and they are what make this usable as a test
source rather than a screencast:

- **Raw.** The display's pixels at the display's own stride. No codec to drift, no
  colour conversion to disagree with `screencap`.
- **VFR.** Every composited frame is compared with the one before it on a sample
  grid; only the ones that differ are numbered and sent. A still screen costs
  nothing, a blinking caret costs two frames, and a **gap between two frame numbers
  is idle time, not a lost frame** — the same rule `screenrecord` applies to its
  video.
- **Timed on the device.** `Image.getTimestamp()` is the presentation time on the
  elapsed clock, which is also the clock `screenrecord` writes into its per-frame
  metadata. A frame number here and a frame in a recording are comparable numbers.

A slow consumer loses its own frames (newest wins) and is disconnected if it
stalls for two seconds; it never slows the screen down.

## The Python client

`client/` is the installable `screenstream-client` distribution. It has no
runtime dependencies beyond the standard library; ffmpeg is used only when a
frame is written as a PNG.

```bash
pip install screenstream-client
# or, from a checkout, without installing:
python3 client/stream.py --port 7200 --seconds 5 --png out/stream

screenstream-stream --port 7200 --seconds 5 --frames-dir out/stream
screenstream-fmp4 --seconds 10 --out out/live.mp4
```

The commands keep the flags of the scripts they replace: `screenstream-stream`
takes `--host`, `--port`, `--frames`, `--seconds`, `--frames-dir`/`--png` and
`--quiet`; `screenstream-fmp4` takes `--host`, `--port`, `--seconds` and
`--out`. `python3 client/stream.py` and `python3 client/fmp4.py` remain thin
wrappers over the same code.

Attached to a 720x1600 capture started at half size, it prints one line per
frame:

```console
$ screenstream-stream --port 41963 --seconds 8 --frames-dir out/stream
stream: attached to 127.0.0.1:41963
frame      8  720x1600  stride 2880     4.6 MB  ts 260874333344086 ns  (+0.0 ms)
frame      9  720x1600  stride 2880     4.6 MB  ts 260877339461933 ns  (+3006.1 ms)
frame     10  720x1600  stride 2880     4.6 MB  ts 260880355044471 ns  (+3015.6 ms)
stream: 3 frame(s) over 6.0 s of screen time, numbers 8..10, gaps 3006.1..3015.6 ms
```

Those are pixels a consumer received over the socket, written to PNG without an
encoder on the phone:

![A phone screen received as raw frames: Termux running top, with the extra-keys row and a list of processes; no status bar or notification](images/stream-hero.png)

As a library:

```python
from screenstream_client import connect, read_fmp4, save_png

with connect("127.0.0.1", 7100) as link:
    frame = link.wait_for_change(5.0)        # None when a still screen sends nothing
    print(frame.number, frame.timestamp_ns, frame.size)
    save_png(frame, "out/frame.png")

    for number, timestamp_ns, size, pixels in link.frames():
        ...
```

`connect(host, port)` retries while the capture is starting and returns a
connection; `frames()` yields `(number, timestamp_ns, size, pixels)` until the
source closes; `wait_for_change(timeout, since=frame_number)` returns the next
frame or `None`; `read_fmp4(source)` yields the complete boxes of an init
segment or a saved file. An unknown protocol major raises a `ProtocolError`
whose message is a sentence.

### The recording's frame timeline

A recording is an MP4 plus a CSV sidecar. The MP4 stores each frame's position
in its own timescale; the sidecar names the device clock's reading for each one,
so a test does not need `ffprobe` to answer "which frame was on screen at
`device_ns`". The app writes it beside the recording at finalisation:
`screen-20260101-120000.mp4` gets `screen-20260101-120000.frames.csv`, with
comment lines for `recording_from_ns` and `timescale` and then
`number,pts_ms,device_ns` rows. [The app page](app.md#the-frame-timeline-beside-the-recording)
documents the columns; this page is the reader.

```python
from screenstream_client import nearest_frame, read_timeline

timeline = read_timeline("out/recordings/screen-20260101-120000.frames.csv")
print(timeline.recording_from_ns, timeline.timescale, len(timeline.frames))

frame = nearest_frame("out/recordings/screen-20260101-120000.frames.csv", ts_ns)
if frame is not None:
    print(frame.number, frame.pts_ms, frame.device_ns)
```

`read_timeline(source)` accepts a path, a CSV string, bytes, or a text/binary
file object and returns a `FrameTimeline` of `FramePoint(number, pts_ms,
device_ns)` rows; `nearest_frame(source, device_ns)` returns the closest row or
`None` for an empty timeline. A tie goes to the earlier frame. A malformed row
raises `ValueError` with its line number rather than silently shortening the
timeline, and a file without the three columns is refused: a mapping that is
wrong by a row is worse than one that says it cannot be read.

## The UI stream: snapshots and events

The pixel stream has a sibling on port 7102 while the app's accessibility
service is enabled: the same screen as a tree, plus the events that caused it.
The client reads the 44-byte `SSUI` header and its UTF-8 payload, and yields one
of two objects. The wire, the consent rule and the redaction rule are the
contract in [ui-stream.md](ui-stream.md); this section is the consumer.

The stream is read-only. A tap or a whole script is a control call
(`ui_tap`, `ui_swipe`, `ui_sequence`), not a message on 7102, so `UiStream`
does not grow gesture methods: it would have to shell out to `adb` and speak
the `content call` reply grammar. The host-side helper that does shell out is
`screenstream_client.run`; [the end-to-end page](e2e.md) is its contract. The
grammar and the reply fields are in
[ui-stream.md](ui-stream.md#gestures) and
[control-surface.md](control-surface.md).

| message | payload | object |
|---|---|---|
| snapshot, `format=json` | the JSON tree `ui` writes | `Snapshot` with a `UiNode` root |
| snapshot, `format=xml` | the `uiautomator` `hierarchy` document | `Snapshot` with an `ElementTree` element and a `UiNode` root |
| snapshot, `format=text` | one visible label per line | `Snapshot` with `.lines` |
| event | the `events.ndjson` JSON line | `Event` |

All three snapshot renderings come from one `revision`; a password node is
empty in every one. `device_ns` is the elapsed-realtime clock the pixel frames
use, so a snapshot and a frame with the same `device_ns` are the same moment.

```python
from screenstream_client.ui import Event, Snapshot, UiStream

with UiStream("127.0.0.1", 7102, format="json") as ui:
    for message in ui:
        if isinstance(message, Snapshot):
            print(message.revision, message.device_ns)
            print(message.root.text_of(text="Continue"))
            print(message.root.find(id="org.example:id/button").bounds)
            print(message.describe())          # the text format, from json
        elif isinstance(message, Event):
            print(message.type_name, message.snapshot)  # revision or None
```

`UiNode.find(id=..., cls=..., text=..., desc=..., contains=False)` walks the
tree in document order and returns the first match; `find_all` returns every
one; `text_of(...)` returns the matched node's text, else its description, and
`describe()` renders the text format. `Snapshot.tree` is a `UiNode` for `json`,
an `ElementTree` element for `xml` (also `Snapshot.xml_root`), and the lines for
`text`; `Snapshot.root` is the `UiNode` for both `json` and `xml`, so the same
query works on either.

`UiStream` reconnects when the source drops and keeps reading: the server sends
its current snapshot on attach, and the client skips any snapshot whose
`revision` is not newer than the last one it yielded. An event's `snapshot`
names that revision, or is `None` when the burst was coalesced. A major version
other than 1 raises `UiProtocolError` and is not retried; a frame with a flag
bit this client does not know is skipped, so a newer server can add a message
kind without breaking the reader. A frame that stops mid-header or mid-payload
raises `TruncatedFrame`, which the reconnect loop treats exactly like a clean
close.

The command-line client prints one snapshot by default, follows events with
`--follow`, and writes the app's recording layout with `--out`:

```bash
screenstream-ui --port 7102 --format json --count 1
screenstream-ui --follow --format text --timeout 0
screenstream-ui --follow --out out/ui --format json --timeout 60
```

`--count N` stops after N snapshots (default 1); `--follow` prints one line per
event with its revision until `--timeout` expires (`0` runs until interrupted).
`--out DIR` writes into DIR the same files the app's recorder writes: `DIR` is
the `<files>/ui` directory, with `index.csv`, `events.ndjson`,
`ui-NNNNN.<ext>` and `latest.<ext>`. A refused port exits non-zero with the
address and the operating system's reason. The offline tests use a scripted
loopback server; the live test is skipped unless `SCREENSTREAM_UI=1`, because
enabling the accessibility service is a person's act and the emulator CI cannot
do it.

## Publishing: PyPI, for the client

The client and the AAR are one release with one version. `client/pyproject.toml`
carries the same number as `build.gradle.kts` and `build.sh`;
`test/test_client.py` fails if they disagree, and the release workflow refuses a
tag whose version is not the one in `pyproject.toml`. The three files and the tag
move together, so a release has one number for the AAR, the APK and
`screenstream-client`, not three independent versions.

```bash
pip install -e client              # from a checkout, for development
python3 -m build client --outdir dist
```

Both archives carry the licence: `client/LICENSE` is a copy of the repository's
GPL-3.0 text, named explicitly by `license-files` in `client/pyproject.toml`
(PEP 639 forbids a path outside the project directory), so `LICENSE` is in the
wheel's `.dist-info/licenses/` and at the sdist's root. `test/test_client.py`
builds both and fails if the text is missing or the metadata stops naming
`GPL-3.0-or-later`.

The `pypi` job in `.github/workflows/release.yml` uses PyPI **trusted
publishing**, so there is no token secret: it builds `client/` and uploads the
wheel and sdist with `pypa/gh-action-pypi-publish`. Two pieces of setup live
outside this repository and cannot be verified from a checkout:

- A trusted publisher on PyPI for the project `screenstream-client`: owner
  `MBanucu`, repository `screenstream`, workflow `release.yml`, environment
  `pypi`.
- An environment named `pypi` in the repository's settings; the job names it so
  a release can require approval before it uploads.

Until those exist the `pypi` job fails at the upload, after the Maven job has
done its own work (the APK is a separate workflow and still runs alongside). That
is deliberate: it is better than storing a PyPI token as a secret or uploading
from an unverified identity, and the version check happens before anything is
built. The client waits for Maven because a PyPI filename can never be replaced:
a failed AAR release must not burn a client version that has nothing to install
against. The Maven side is in [library.md](library.md), and the order of a whole
release is in [release.md](release.md).

## See also

[README](../README.md) · [client](client.md) · [app](app.md) · [library](library.md) · [control surface](control-surface.md) · [release](release.md) · [Termux build](termux-build.md) · [limits](limits.md)
