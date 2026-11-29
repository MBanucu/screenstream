# Limits and follow-ups

What the capture is not, and what is still open around it. The
[front page](../README.md) has the properties and the routes to the other
pages.

## Limits

- One capture per process. The raw port defaults to **7100** and the encoded port
  to **7101**, but `start` takes `port` and `encoded_port`; `0` asks the kernel
  for a free one, and `start` and `status` report the ports actually bound.
  [app.md](app.md) has the extras and the state file.
- Frames are the display, not one app's window — a dialog in front is in the frame.
- One video track, no audio. `record` and `recording` write an H.264 MP4
  (a fragmented one) from the frames the capture already has, into the app's
  `recordings/` directory; the socket and the file are the same capture, and
  `recording`/`stop` finalises the file. The fragments are written and flushed as
  the run goes, so a killed run keeps the frames it got to, though the frame
  timeline beside it is only written at a clean finalisation. The measurements
  are in [app.md](app.md#recording-to-a-file).
- `scale=2` is the compositor's, not a downscale afterwards, so it is cheap; there is
  nothing between full size and half size. It is also the lever that lets the
  recorder keep up with a changing screen — a quarter of the pixels, at half
  resolution. See the numbers in [app.md](app.md#recording-to-a-file).
- The UI stream is the other half: frames are pixels, the UI stream is the
  accessibility tree, and neither is the other. That half has its own consent,
  scope and limits, documented separately: it is **off by default** — no
  accessibility grant, no listener — and while enabled it is the app's one
  service and one loopback port, **7102**. A `FLAG_SECURE` window withholds both
  the tree and the pixels. [ui-stream.md](ui-stream.md) is the contract.

## Follow-ups for the control surface

The library module is extracted and screenstream is built on it, but issue #6 is
not finished:

- **Publish a version.** `io.github.mbanucu:android-control-surface` builds,
  tests and signs locally; no version of it is on Maven Central yet, so the
  coordinate in [library.md](library.md) is the intended one and the screenstream
  POM that names it cannot resolve from Central until it exists.
- **Migrate wireless-adb-keeper.** Its `ControlProvider`, `ControlReceiver` and
  `ControlToken` are the same code; move it onto the AAR and delete the copies.
- **One client.** Point `keeperctl.sh` at the shared Python client
  (`client/screenstream_client`) instead of its own `sed`/`awk` reply parser,
  and have adb-harness drive screenstream through the same client.
- **Token for screenstream itself.** The base supports one; screenstream
  deliberately configures none, so its existing replies and callers are
  unchanged. Turning it on is a separate decision.

## See also

[README](../README.md) · [client](client.md) · [app](app.md) · [library](library.md) · [control surface](control-surface.md) · [release](release.md) · [Termux build](termux-build.md) · [UI stream](ui-stream.md) · [limits](limits.md)
