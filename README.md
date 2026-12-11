# screenstream

![The screenstream app: state streaming, 1440x3200, port 7100, Start and Stop, Record and Stop recording, the half-size box, and the UI stream's accessibility grant](docs/images/app-ui.png)

The app, with a capture running.

**Seeing what an Android phone's screen does, frame by frame, from outside the
phone is awkward.** `screencap` is a round trip per picture, `screenrecord` writes
a video somebody then has to decode, and a MediaProjection is normally visible only
to the app that holds it. screenstream puts the display on a local TCP port as raw
frames, shipped two ways from the same sources: an app you install and drive over
adb, and a library an app or a test framework embeds.

- **Raw, not a recording.** Frames come from the compositor as RGBA_8888, straight
  out of an `ImageReader`, and go onto the wire with no encoder and no container —
  nothing is remuxed, nothing is keyframed.
- **Only when the screen changes.** One message per compositor frame, at the rate
  the display actually changes; a still screen sends nothing.
- **Named in device time.** Every frame carries the device presentation time in
  nanoseconds on the elapsed clock, so it lines up with `dumpsys` and
  `screenrecord`.
- **One capture, many consumers.** Any number of readers attach to the port and
  share the same frame buffers rather than each getting a copy.
- **Two surfaces, one source.** The APK and the AAR are built from the same code;
  an in-process consumer can `subscribe` without a socket at all.

| | |
|---|---|
| Transport | TCP `127.0.0.1:7100` (default; a start may choose or ask for an ephemeral port), any number of consumers |
| Payload | RGBA_8888, `stride * height` bytes per frame |
| Rate | only when the screen changes (VFR) |
| Timing | device presentation time, nanoseconds, elapsed clock |
| Min SDK | 24 |
| Cost | about 18 MB per frame at 1440x3200 — `scale=2` quarters that |

## Install

One line per surface; each page starts from the same place.

| surface | install |
|---|---|
| Python client | `pip install screenstream-client` |
| The app | `bash build.sh apk && adb install -r out/screenstream-app.apk` |
| The library | `implementation("io.github.mbanucu:screenstream:0.6.3")` |

The version in these lines is bumped by `tools/release.sh`, which writes the
same number into the catalog, the client and [docs/library.md](docs/library.md);
`test/test_release_versions.py` fails if they drift.

The version above and the APK a run installs are pinned separately: the package
and library carry the release number, while `Run` installs the 0.4.0 APK by
default and records its SHA in `run.json`. See
[the pin](docs/e2e.md#the-pin).

## Where to go

| page | audience | what it covers |
|---|---|---|
| [docs/README.md](docs/README.md) | everyone | the index: every page, its surface and its test command |
| [docs/client.md](docs/client.md) | Python user | the wire format, the client, PyPI publishing |
| [docs/app.md](docs/app.md) | phone user | install, adb and the control provider, recording, the live H.264 view, Twitch, consent |
| [docs/library.md](docs/library.md) | app developer | the AAR API, the control-surface library, test frameworks, Maven publishing |
| [docs/control-surface.md](docs/control-surface.md) | integrator | the frozen control contract, schema 1 |
| [docs/release.md](docs/release.md) | maintainer | the two builds, the APK release, a release checklist |
| [docs/termux-build.md](docs/termux-build.md) | on-device builder | Gradle on Termux, measured build times |
| [docs/ui-stream.md](docs/ui-stream.md) | test author | the accessibility tree and events on 7102: consent, redaction, the wire; off by default |
| [docs/e2e.md](docs/e2e.md) | test author | one run directory: start, record, mark, act, stop, restore and the frame map |
| [docs/limits.md](docs/limits.md) | everyone | the limits, and the follow-ups around the control surface |

## Consent

Capturing the display is not a permission an app can hold: the system asks every
time. The app's default is a person tapping **Start now**. The accessibility-service
clicker and the per-run `PROJECT_MEDIA` app-op are opt-in automation: the app never
sets the app-op and installs with no grant, and a standing grant is fine for a test
phone but wrong for anything shipped — while it is set, anything able to start the
activity can capture the screen with no tap and no visible consent. The three
answers, and how the headless recipes use and revoke the app-op, are in
[docs/app.md](docs/app.md).

## Licence

GPL-3.0-or-later. The full text is in [LICENSE](LICENSE); the SPDX identifier is
`GPL-3.0-or-later`. Copyright (C) 2026 Michael Banucu.

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. It is distributed in the hope that it will be useful, but WITHOUT ANY
WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A
PARTICULAR PURPOSE. See the GNU General Public License for more details.
