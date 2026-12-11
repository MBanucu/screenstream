# Images

The pictures the docs show, where they came from and how to make them again.
`app-ui.png` is on the [front page](../../README.md); `stream-hero.png` is on
[the client page](../client.md). House rules:
[MBanucu/phone-link-proxy#141](https://github.com/MBanucu/phone-link-proxy/issues/141).

| file | alt text | provenance |
|---|---|---|
| `app-ui.png` | The screenstream app's own screen: state streaming, 1440x3200, frames changed, port 7100, Start and Stop, Record and Stop recording, the half-size box, and the UI stream's accessibility grant | Blackview XPLORE 2, Android 15 (DokeOS 4.2), screenstream 0.6.2 plus the window-inset fix in `StreamUiActivity`, built on the phone with `VERSION_CODE=603 bash build.sh apk` (APK sha256 `2312402b6cfe22333db9990bd4dd923ab2625c606f3b0604854231e2e0d2daea`), installed as `io.github.mbanucu.screenstream.app.uitest` so the release-signed 0.6.2 stayed in place. Captured 2026-12-11 with `adb exec-out screencap -p` while streaming on port 7100; status and navigation bars cropped and the width halved to 720. |
| `stream-hero.png` | A phone screen received as raw frames: Termux running `top`, with the extra-keys row and a list of processes; no status bar or notification | Blackview XPLORE 2, Android 15 (DokeOS 4.2), screenstream app 0.5.1, APK sha256 `93839572e162f6081d6440333793b26576bb2f513bf45bc338583fd4c3efddba`, captured 2026-11-30 with the app started by `capture start --source stream`. The still is frame `10`, `ts 260880355044471 ns`, written by `screenstream-stream --port 41963 --seconds 8 --frames-dir out/stream` from the RGBA bytes it received; it is 720x1600 because that run started with `scale=2`. No account, phone number, SSID or notification is visible, and the status bar is outside the captured display area. |

## Regenerating

```console
$ capture start --dir run --serial XPLO2EEA0001541 --source stream
capture: stream recording, events in run/events.jsonl
$ PORT=$(adb -s XPLO2EEA0001541 shell 'content call --uri content://io.github.mbanucu.screenstream.control --method status' \
    | sed -n 's/.*port=\([0-9]*\).*/\1/p' | head -1)
$ adb -s XPLO2EEA0001541 forward "tcp:$PORT" "tcp:$PORT"
$ screenstream-stream --port "$PORT" --seconds 8 --frames-dir out/stream
$ capture stop --dir run
```

The screen must be changing while the client is attached (the stream is VFR and
a still screen sends nothing); Termux running `top` was used here. Pick a frame
under 500 KB, leave the console above it in the README as text, and update this
table with the device, app version, SHA-256, date and the frame's `ts_ns`.
