"""The command-line clients: raw frames, the encoded stream, and the UI tree."""

import argparse
import os
import socket
import sys
import time

from .fmp4 import base_ns
from .ui import (
    Event,
    Snapshot,
    UiConnectionError,
    UiProtocolError,
    UiStream,
)
from .wire import (
    ConnectionClosed,
    ProtocolError,
    SaveError,
    ScreenstreamError,
    connect,
    save_png,
)

INDEX_HEADER = "n,device_ns,wall_ms,revision,trigger,bytes,format"
SNAPSHOT_EXT = {"json": "json", "xml": "xml", "text": "txt"}


def stream_main(argv=None) -> int:
    """Reads the phone's raw screen stream and prints its shape."""
    parser = argparse.ArgumentParser(
        description="Read frames from the phone's raw screen stream.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7100)
    parser.add_argument("--frames", type=int, default=0, help="stop after this many frames")
    parser.add_argument("--seconds", type=float, default=5.0,
                        help="stop after this long (0 waits for --frames)")
    parser.add_argument("--frames-dir", "--png", dest="png", default="",
                        help="write frames here, as .png")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    started = time.monotonic()
    limit = None if args.seconds <= 0 else started + args.seconds
    try:
        link = connect(args.host, args.port, 10 if limit is None else args.seconds)
    except (ScreenstreamError, OSError) as failed:
        print("stream: %s" % failed, file=sys.stderr)
        return 1
    if not args.quiet:
        print("stream: attached to %s:%d" % (args.host, args.port))

    count = 0
    numbers = []
    stamps = []
    written = []
    try:
        while True:
            if limit is not None and time.monotonic() > limit:
                break
            if args.frames and count >= args.frames:
                break
            timeout = 0.5 if limit is None else max(0.05, limit - time.monotonic())
            frame = link.read_frame(timeout)
            if frame is None:
                continue
            gap = (frame.timestamp_ns - stamps[-1]) / 1e6 if stamps else 0.0
            if not args.quiet:
                print("frame %6d  %dx%d  stride %d  %6.1f MB  ts %d ns  (+%.1f ms)"
                      % (frame.number, frame.width, frame.height, frame.stride,
                         frame.size / 1e6, frame.timestamp_ns, gap))
            numbers.append(frame.number)
            stamps.append(frame.timestamp_ns)
            count += 1
            if args.png:
                path = "%s/frame-%05d-%d.png" % (args.png, frame.number,
                                                  frame.timestamp_ns)
                written.append(save_png(frame, path))
    except ConnectionClosed:
        pass
    except (ProtocolError, SaveError) as failed:
        print("stream: %s" % failed, file=sys.stderr)
        return 1
    finally:
        link.close()

    if not count:
        print("stream: no frames in that window (a still screen sends none)")
        return 0
    spent = (stamps[-1] - stamps[0]) / 1e9 if count > 1 else 0.0
    gaps = [(b - a) / 1e6 for a, b in zip(stamps, stamps[1:])]
    print("stream: %d frame(s) over %.1f s of screen time, numbers %d..%d, "
          "gaps %.1f..%.1f ms" % (count, spent, numbers[0], numbers[-1],
                                  min(gaps) if gaps else 0.0, max(gaps) if gaps else 0.0))
    for png in written:
        print("  %s" % png)
    return 0


def fmp4_main(argv=None) -> int:
    """Attaches to the encoded stream and saves what it sends."""
    parser = argparse.ArgumentParser(
        description="Attach to the encoded stream and save what it sends.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7101)
    parser.add_argument("--seconds", type=float, default=10.0,
                        help="how long to listen (0 runs until killed)")
    parser.add_argument("--out", default="live.mp4",
                        help="where to write the fragmented MP4")
    args = parser.parse_args(argv)

    started = time.monotonic()
    deadline = started + args.seconds if args.seconds > 0 else None
    total = 0
    head = b""
    reported = False
    try:
        with socket.create_connection((args.host, args.port), timeout=5) as link, \
                open(args.out, "wb") as out:
            link.settimeout(1.0)
            while deadline is None or time.monotonic() < deadline:
                try:
                    chunk = link.recv(1 << 16)
                except socket.timeout:
                    continue
                if not chunk:
                    break
                out.write(chunk)
                total += len(chunk)
                if not reported and len(head) < (1 << 16):
                    head += chunk
                    found = base_ns(head)
                    if found is not None:
                        print("base_ns=%d (device clock, ns)" % found)
                        reported = True
    except OSError as failed:
        print("could not read the stream: %s" % failed, file=sys.stderr)
        return 1
    span = time.monotonic() - started
    if not reported:
        print("base_ns=unknown (no udta in the init segment)")
    print("%s: %d bytes in %.1fs (%.0f KiB/s)" % (args.out, total, span, total / 1024 / span))
    return 0 if total else 1


class _UiDirectory:
    """Writes the #36 layout from the frames the socket carries.

    ``index.csv``, ``events.ndjson``, ``ui-NNNNN.<ext>`` and ``latest.<ext>``
    are byte-for-byte what the app's recorder writes for the same messages.
    The CLI is a fresh run, so the directory is truncated at start. Snapshot
    files and ``latest`` go through a temporary file and ``os.replace``, which
    is the same atomic rename the device uses.
    """

    def __init__(self, directory: str, format: str):
        self.directory = os.path.abspath(directory)
        os.makedirs(self.directory, mode=0o700, exist_ok=True)
        self.format = format
        self.extension = SNAPSHOT_EXT[format]
        self.n = 0
        self.index = open(os.path.join(self.directory, "index.csv"),
                          "w", encoding="utf-8", newline="")
        self.index.write(INDEX_HEADER + "\n")
        self.index.flush()
        self.events = open(os.path.join(self.directory, "events.ndjson"),
                           "wb")

    def _atomic(self, name: str, payload: bytes) -> None:
        path = os.path.join(self.directory, name)
        temporary = path + ".tmp"
        with open(temporary, "wb") as out:
            out.write(payload)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temporary, path)

    def write_snapshot(self, snapshot: Snapshot) -> str:
        self.n += 1
        name = "ui-%05d.%s" % (self.n, self.extension)
        self._atomic(name, snapshot.raw)
        self._atomic("latest.%s" % self.extension, snapshot.raw)
        self.index.write("%d,%d,%d,%d,%s,%d,%s\n" % (
            self.n, snapshot.device_ns, int(time.time() * 1000),
            snapshot.revision, "start" if self.n == 1 else "change",
            len(snapshot.raw), self.format))
        self.index.flush()
        return name

    def write_event(self, event: Event) -> None:
        payload = event.raw
        self.events.write(payload)
        if not payload.endswith(b"\n"):
            self.events.write(b"\n")
        self.events.flush()

    def close(self) -> None:
        self.index.close()
        self.events.close()


def _print_snapshot(snapshot: Snapshot) -> None:
    """Prints the snapshot payload as ``ui`` would have written it."""
    text = snapshot.text
    sys.stdout.write(text)
    if not text.endswith("\n"):
        sys.stdout.write("\n")


def _follow_snapshot(snapshot: Snapshot) -> None:
    width, height = snapshot.screen
    print("snapshot revision=%d device_ns=%d format=%s screen=%dx%d" % (
        snapshot.revision, snapshot.device_ns, snapshot.format, width, height))


def _follow_event(event: Event) -> None:
    revision = "null" if event.snapshot is None else str(event.snapshot)
    print("event n=%d type=%s revision=%s device_ns=%d package=%s class=%s" % (
        event.n, event.type_name, revision, event.device_ns, event.package,
        event.cls))


def ui_main(argv=None) -> int:
    """Follows the UI stream and prints or saves what it carries."""
    parser = argparse.ArgumentParser(
        description="Read the phone's accessibility snapshots and events.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=7102)
    parser.add_argument("--format", choices=("json", "xml", "text"),
                        default="json",
                        help="snapshot format to print and save (default json)")
    parser.add_argument("--count", type=int, default=None,
                        help="stop after this many snapshots (default 1)")
    parser.add_argument("--follow", action="store_true",
                        help="print one line per snapshot/event until timeout")
    parser.add_argument("--out", default="",
                        help="write the #36 layout here: index.csv, "
                             "events.ndjson, ui-NNNNN.<ext>, latest.<ext>")
    parser.add_argument("--timeout", type=float, default=10.0,
                        help="seconds to wait; with --follow, 0 runs until "
                             "interrupted")
    args = parser.parse_args(argv)

    count = args.count
    if count is None and not args.follow:
        count = 1
    if count is not None and count < 0:
        parser.error("--count cannot be negative")

    connect_timeout = args.timeout if args.timeout > 0 else 10.0
    stream = UiStream(args.host, args.port, args.format,
                      connect_timeout=connect_timeout,
                      read_timeout=min(1.0, max(0.05, connect_timeout)),
                      reconnect_delay=0.2)
    timeout = args.timeout if args.timeout > 0 else None
    writer = None
    snapshots = 0
    try:
        with stream:
            if args.out:
                writer = _UiDirectory(args.out, args.format)
            for message in stream.messages(timeout):
                if isinstance(message, Snapshot):
                    snapshots += 1
                    if writer is not None:
                        writer.write_snapshot(message)
                    if args.follow:
                        _follow_snapshot(message)
                    else:
                        _print_snapshot(message)
                    if count is not None and snapshots >= count:
                        break
                else:
                    if writer is not None:
                        writer.write_event(message)
                    if args.follow:
                        _follow_event(message)
    except (UiProtocolError, UiConnectionError, ScreenstreamError, OSError) as failed:
        print("ui: %s" % failed, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    finally:
        if writer is not None:
            writer.close()
        stream.close()

    if not args.follow and snapshots == 0:
        print("ui: no snapshot arrived within %.1f s; is the UI stream started "
              "and accessibility enabled?" % args.timeout, file=sys.stderr)
        return 1
    return 0
