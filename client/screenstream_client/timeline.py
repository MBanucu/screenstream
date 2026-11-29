"""The recording's frame sidecar: ``device_ns`` to the nearest recorded frame.

The app writes an MP4 and, at finalisation, a CSV beside it mapping every frame
it kept to the device clock. That mapping is otherwise only implicit: the MP4
holds presentation times in its own timescale, and the control reply holds the
device time of the file's zero, so answering "which picture was on screen at
``device_ns``" used to mean running ``ffprobe`` and knowing the timescale.

The sidecar starts with comment lines and then a CSV table::

    # screenstream frame timeline
    # recording_from_ns=95999918885000
    # timescale=90000
    number,pts_ms,device_ns
    0,0,95999918885000
    1,99,96000018885000

:func:`read_timeline` parses it; :func:`nearest_frame` returns the frame whose
``device_ns`` is closest to an instant. Both are offline: they read a path, a
byte string or a binary/text file-like object and open no socket.
"""

import csv
import io
import os
from typing import Iterable, List, NamedTuple, Optional, Tuple


class FramePoint(NamedTuple):
    """One recorded frame: its number, file time and device time."""

    number: int
    pts_ms: int
    device_ns: int


class FrameTimeline(NamedTuple):
    """A parsed sidecar: its base and timescale, and every frame in file order."""

    recording_from_ns: Optional[int]
    timescale: Optional[int]
    frames: Tuple[FramePoint, ...]

    def nearest(self, device_ns: int) -> Optional[FramePoint]:
        """The frame closest to ``device_ns``, or ``None`` for an empty file.

        A tie goes to the earlier frame: a check that lands halfway between two
        captures is, if anything, a question about the picture already on screen.
        """
        if not self.frames:
            return None
        return min(self.frames, key=lambda frame: (abs(frame.device_ns - device_ns),
                                                   frame.number))


def _read_all(source) -> str:
    if isinstance(source, (bytes, bytearray, memoryview)):
        return bytes(source).decode("utf-8")
    if isinstance(source, str):
        # A path has no line break; a CSV literal does. This keeps the common
        # ``read_timeline("out/...frames.csv")`` working and still allows an
        # in-memory table, without a second function.
        if "\n" not in source and "\r" not in source:
            with open(source, "r", encoding="utf-8", newline="") as handle:
                return handle.read()
        return source
    if isinstance(source, os.PathLike):
        with open(source, "r", encoding="utf-8", newline="") as handle:
            return handle.read()
    read = getattr(source, "read", None)
    if read is not None:
        data = read()
        return data.decode("utf-8") if isinstance(data, bytes) else data
    return "".join(source)


def _comment_value(line: str, key: str) -> Optional[int]:
    body = line[1:].strip()
    if not body.startswith(key + "="):
        return None
    try:
        return int(body.split("=", 1)[1].strip())
    except ValueError:
        return None


def read_timeline(source) -> FrameTimeline:
    """Parse a frame sidecar from a path, bytes, or a text/binary file object.

    Comment lines are metadata. The first non-comment line is the column header;
    its ``number``, ``pts_ms`` and ``device_ns`` columns may be in any order. A
    malformed row raises :class:`ValueError` with its line number, because a
    timeline that is silently short would map a check to the wrong picture.
    """
    base_ns: Optional[int] = None
    timescale: Optional[int] = None
    rows: List[FramePoint] = []
    header: Optional[List[str]] = None
    for number, line in enumerate(_read_all(source).splitlines(), 1):
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            value = _comment_value(stripped, "recording_from_ns")
            if value is not None:
                base_ns = value
            value = _comment_value(stripped, "timescale")
            if value is not None:
                timescale = value
            continue
        cells = next(csv.reader([stripped]))
        if header is None:
            header = [cell.strip() for cell in cells]
            missing = {"number", "pts_ms", "device_ns"} - set(header)
            if missing:
                raise ValueError("line %d: the header has no %s column"
                                 % (number, ", ".join(sorted(missing))))
            continue
        try:
            values = {name: int(cells[index])
                      for index, name in enumerate(header)}
        except (ValueError, IndexError) as broken:
            raise ValueError("line %d: not a frame row: %s" % (number, line)) from broken
        rows.append(FramePoint(values["number"], values["pts_ms"],
                               values["device_ns"]))
    if header is None:
        raise ValueError("not a frame timeline: no header")
    return FrameTimeline(base_ns, timescale, tuple(rows))


def _as_timeline(source) -> FrameTimeline:
    if isinstance(source, FrameTimeline):
        return source
    if isinstance(source, Iterable) and not isinstance(
            source, (str, bytes, bytearray, memoryview)):
        values = list(source)
        if all(isinstance(value, FramePoint) for value in values):
            return FrameTimeline(None, None, tuple(values))
    return read_timeline(source)


def nearest_frame(source, device_ns: int) -> Optional[FramePoint]:
    """The recorded frame nearest ``device_ns``; see :meth:`FrameTimeline.nearest`."""
    return _as_timeline(source).nearest(device_ns)
