# screenstream

![A phone screen received as raw frames: Termux running top, with the extra-keys row and a list of processes; no status bar or notification](docs/images/stream-hero.png)

Those are pixels a consumer received over the socket, written to PNG without an
encoder on the phone:

```console
$ screenstream-stream --port 41963 --seconds 8 --frames-dir out/stream
stream: attached to 127.0.0.1:41963
frame      8  720x1600  stride 2880     4.6 MB  ts 260874333344086 ns  (+0.0 ms)
frame      9  720x1600  stride 2880     4.6 MB  ts 260877339461933 ns  (+3006.1 ms)
frame     10  720x1600  stride 2880     4.6 MB  ts 260880355044471 ns  (+3015.6 ms)
stream: 3 frame(s) over 6.0 s of screen time, numbers 8..10, gaps 3006.1..3015.6 ms
```

The phone's screen as **raw frames on a local port** — shipped two ways from the
same sources: an app you install and drive over adb, and a library an app or a
test framework embeds.

Not a recording: images come from the compositor as RGBA_8888, straight out of an
`ImageReader`, and go onto the wire without an encoder or a container. Nothing is
remuxed, nothing is keyframed, so a consumer gets the frame the screen showed, not
a picture of it.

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
| The library | `implementation("io.github.mbanucu:screenstream:0.6.0")` |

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
