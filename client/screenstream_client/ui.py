"""The UI stream: accessibility snapshots and events on port 7102.

The pixel stream's sibling. One message is a fixed 44-byte big-endian header
and a UTF-8 payload::

    magic "SSUI"   4 bytes
    version        u16   1 today
    flags          u16   bit 0 snapshot, bit 1 event
    device_ns      u64   elapsed realtime at the read
    event_time_ms  u64   uptime; 0 when not from an event
    revision       u64   monotonic snapshot revision; 0 for a coalesced event
    format         u32   0 xml, 1 json, 2 text, 3 event-json
    type           u32   AccessibilityEvent type; 0 for a snapshot
    payload length u32
    payload        ...   UTF-8

A snapshot is the same bytes ``ui`` writes for one format; an event payload is
the same JSON line ``events.ndjson`` carries. :class:`UiStream` reads both,
reconnects when the source drops, and never yields a snapshot revision at or
below one it already yielded.

::

    from screenstream_client.ui import UiStream, Snapshot, Event

    with UiStream("127.0.0.1", 7102) as ui:
        for message in ui:
            if isinstance(message, Snapshot):
                print(message.revision, message.root.text_of(text="Continue"))
            else:
                print(message.type_name, message.snapshot)

No dependency beyond the standard library.
"""

import json
import re
import socket
import struct
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any, Optional, Tuple

from .wire import ConnectionClosed, ProtocolError, ScreenstreamError

MAGIC = b"SSUI"
VERSION = 1
HEADER = struct.Struct(">4sHHQQQIII")
HEADER_BYTES = HEADER.size
MAX_PAYLOAD_BYTES = 64 * 1024 * 1024

FLAG_SNAPSHOT = 1
FLAG_EVENT = 1 << 1
KNOWN_FLAGS = FLAG_SNAPSHOT | FLAG_EVENT

FORMAT_XML = 0
FORMAT_JSON = 1
FORMAT_TEXT = 2
FORMAT_EVENT_JSON = 3
FORMATS = {"xml": FORMAT_XML, "json": FORMAT_JSON, "text": FORMAT_TEXT}
FORMAT_NAMES = {FORMAT_XML: "xml", FORMAT_JSON: "json",
                FORMAT_TEXT: "text", FORMAT_EVENT_JSON: "event-json"}

BOUNDS = re.compile(r"^\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]$")

# Returned by the reader for a well-formed message carrying a flag bit this
# version does not understand. The stream skips it and stays attached.
_SKIP = object()


class UiError(ScreenstreamError):
    """The UI stream could not be read, or was not a UI stream."""


class UiProtocolError(ProtocolError, UiError):
    """The stream speaks a UI version or shape this client cannot read."""


class UiConnectionClosed(ConnectionClosed, UiError):
    """The UI source closed cleanly between frames; the stream reconnects."""


class UiConnectionError(UiError):
    """No UI stream could be reached at the requested address."""


class TruncatedFrame(UiConnectionClosed):
    """A UI frame ended before its header or payload did.

    This is a dropped connection, not a compatibility problem: the reconnect
    loop catches it exactly like :class:`UiConnectionClosed`, and a direct
    ``read`` sees a sentence that says where the frame stopped.
    """


class _Quiet(Exception):
    """No byte arrived before the read timeout; the caller may keep waiting."""


@dataclass(frozen=True)
class Header:
    """The fixed part of one UI frame."""

    version: int
    flags: int
    device_ns: int
    event_time_ms: int
    revision: int
    format: int
    type: int
    payload_length: int

    @property
    def snapshot(self) -> bool:
        return bool(self.flags & FLAG_SNAPSHOT)

    @property
    def event(self) -> bool:
        return bool(self.flags & FLAG_EVENT)

    @property
    def unknown_flags(self) -> int:
        return self.flags & ~KNOWN_FLAGS

    @property
    def format_name(self) -> str:
        return FORMAT_NAMES.get(self.format, "format-%d" % self.format)


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() == "true"
    return bool(value)


def _bounds(value: Any) -> Tuple[int, int, int, int]:
    if value is None:
        return (0, 0, 0, 0)
    try:
        left, top, right, bottom = (int(part) for part in value)
    except (TypeError, ValueError):
        raise UiProtocolError(
            "screenstream: the UI stream sent malformed bounds %r." % (value,))
    return (left, top, right, bottom)


def _xml_bounds(value: Optional[str]) -> Tuple[int, int, int, int]:
    match = BOUNDS.match((value or "").strip())
    if not match:
        raise UiProtocolError(
            "screenstream: the UI stream sent malformed bounds %r." % (value,))
    return tuple(int(part) for part in match.groups())


@dataclass(frozen=True)
class UiNode:
    """One node of the accessibility tree, as plain data.

    A password node's ``text`` and ``desc`` are empty, always: the parser
    enforces the same redaction the device does, so a consumer cannot print a
    password by accident. ``password`` stays true so the field is still
    visible.
    """

    id: str = ""
    cls: str = ""
    pkg: str = ""
    text: str = ""
    desc: str = ""
    bounds: Tuple[int, int, int, int] = (0, 0, 0, 0)
    password: bool = False
    checkable: bool = False
    checked: bool = False
    clickable: bool = False
    enabled: bool = True
    focusable: bool = False
    focused: bool = False
    scrollable: bool = False
    long_clickable: bool = False
    selected: bool = False
    editable: bool = False
    children: Tuple["UiNode", ...] = ()

    def __post_init__(self) -> None:
        if self.password:
            object.__setattr__(self, "text", "")
            object.__setattr__(self, "desc", "")
        if not isinstance(self.children, tuple):
            object.__setattr__(self, "children", tuple(self.children))
        if not isinstance(self.bounds, tuple):
            object.__setattr__(self, "bounds", tuple(self.bounds))
        if len(self.bounds) != 4:
            raise UiProtocolError(
                "screenstream: a UI node needs four bounds, not %r."
                % (self.bounds,))

    def _matches(self, id=None, cls=None, text=None, desc=None,
                 contains=False) -> bool:
        for wanted, actual in ((id, self.id), (cls, self.cls),
                               (text, self.text), (desc, self.desc)):
            if wanted is None:
                continue
            if contains:
                if wanted not in actual:
                    return False
            elif wanted != actual:
                return False
        return True

    def find(self, *, id=None, cls=None, text=None, desc=None,
             contains=False) -> Optional["UiNode"]:
        """The first node in document order matching every given field.

        ``contains=True`` makes the text fields substring matches, which is
        what a check usually wants; the default is exact equality. A call with
        no field returns this node.
        """
        if self._matches(id, cls, text, desc, contains):
            return self
        for child in self.children:
            found = child.find(id=id, cls=cls, text=text, desc=desc,
                               contains=contains)
            if found is not None:
                return found
        return None

    def find_all(self, *, id=None, cls=None, text=None, desc=None,
                 contains=False):
        """Every node in document order matching the fields."""
        found = []
        if self._matches(id, cls, text, desc, contains):
            found.append(self)
        for child in self.children:
            found.extend(child.find_all(id=id, cls=cls, text=text, desc=desc,
                                        contains=contains))
        return found

    def text_of(self, *, id=None, cls=None, text=None, desc=None,
                contains=False, default=None):
        """The visible text of the matching node, else its description.

        With no fields, this node's own text is returned. ``default`` is
        returned when no node matches.
        """
        node = self.find(id=id, cls=cls, text=text, desc=desc,
                         contains=contains)
        if node is None:
            return default
        return node.text if node.text.strip() else node.desc

    def describe(self) -> str:
        """The text rendering of this subtree: one visible label per line.

        This is the same document-order rule as the ``text`` format: a node
        contributes its text, or its description when the text is blank;
        blank nodes contribute nothing. A trailing newline ends each line.
        """
        lines = []
        _describe(self, lines)
        return "".join(line + "\n" for line in lines)


def _describe(node: UiNode, lines) -> None:
    label = node.text if node.text.strip() else node.desc
    if label and label.strip():
        lines.append(label.replace("\r", " ").replace("\n", " "))
    for child in node.children:
        _describe(child, lines)


def _json_node(node: Any) -> Optional[UiNode]:
    if node is None:
        return None
    if not isinstance(node, dict):
        raise UiProtocolError(
            "screenstream: a JSON snapshot node is %s, not an object."
            % type(node).__name__)
    children = tuple(
        child for child in (_json_node(value) for value in node.get("children") or ())
        if child is not None)
    return UiNode(
        id=node.get("id", ""),
        cls=node.get("class", ""),
        pkg=node.get("package", ""),
        text=node.get("text", ""),
        desc=node.get("desc", ""),
        bounds=_bounds(node.get("bounds")),
        password=_as_bool(node.get("password")),
        checkable=_as_bool(node.get("checkable")),
        checked=_as_bool(node.get("checked")),
        clickable=_as_bool(node.get("clickable")),
        enabled=_as_bool(node.get("enabled"), True),
        focusable=_as_bool(node.get("focusable")),
        focused=_as_bool(node.get("focused")),
        scrollable=_as_bool(node.get("scrollable")),
        long_clickable=_as_bool(node.get("long_clickable")),
        selected=_as_bool(node.get("selected")),
        editable=_as_bool(node.get("editable")),
        children=children,
    )


def _xml_node(element: ET.Element) -> UiNode:
    return UiNode(
        id=element.get("resource-id", ""),
        cls=element.get("class", ""),
        pkg=element.get("package", ""),
        text=element.get("text", ""),
        desc=element.get("content-desc", ""),
        bounds=_xml_bounds(element.get("bounds")),
        password=_as_bool(element.get("password")),
        checkable=_as_bool(element.get("checkable")),
        checked=_as_bool(element.get("checked")),
        clickable=_as_bool(element.get("clickable")),
        enabled=_as_bool(element.get("enabled"), True),
        focusable=_as_bool(element.get("focusable")),
        focused=_as_bool(element.get("focused")),
        scrollable=_as_bool(element.get("scrollable")),
        long_clickable=_as_bool(element.get("long-clickable")),
        selected=_as_bool(element.get("selected")),
        children=tuple(_xml_node(child) for child in element.findall("node")),
    )


def _xml_root(element: ET.Element) -> Optional[UiNode]:
    nodes = [_xml_node(child) for child in element.findall("node")]
    if not nodes:
        return None
    if len(nodes) == 1:
        return nodes[0]
    # A hierarchy normally has one root; several windows may be wrapped. Keep
    # every node reachable for find()/describe() without pretending one is the
    # parent.
    return UiNode(cls="hierarchy", children=tuple(nodes))


@dataclass(frozen=True)
class Snapshot:
    """One revision of the screen, in one of the three snapshot formats.

    ``raw`` is the payload exactly as it arrived. ``tree`` depends on the
    format: a :class:`UiNode` root for ``json``, an ``ElementTree`` element for
    ``xml``, and a tuple of lines for ``text``. ``root`` is a :class:`UiNode`
    for both ``json`` and ``xml``, so the same query works on either; it is
    None for ``text``.
    """

    device_ns: int
    event_time_ms: int
    revision: int
    format: str
    raw: bytes
    tree: Any
    v: int = 1
    screen: Tuple[int, int] = (0, 0)
    rotation: int = 0
    package: str = ""
    window: str = ""
    root: Optional[UiNode] = field(default=None)

    @property
    def text(self) -> str:
        """The payload decoded as UTF-8, whatever the format."""
        return self.raw.decode("utf-8")

    @property
    def xml_root(self) -> Optional[ET.Element]:
        """The parsed ``hierarchy`` element, or None for the other formats."""
        return self.tree if isinstance(self.tree, ET.Element) else None

    @property
    def lines(self):
        """The text format's lines; for json/xml, the lines describe() gives."""
        if self.format == "text":
            return self.text.splitlines()
        return self.describe().splitlines()

    def describe(self) -> str:
        """The tree rendered as the text format, from any of the three."""
        if self.root is not None:
            return self.root.describe()
        return self.text

    def __str__(self) -> str:
        return self.describe()

    @classmethod
    def from_payload(cls, header: Header, payload: bytes) -> "Snapshot":
        fmt = FORMAT_NAMES.get(header.format)
        if fmt not in ("xml", "json", "text"):
            raise UiProtocolError(
                "screenstream: snapshot format %d is not one this client "
                "reads (xml, json or text)." % header.format)
        raw = payload
        if fmt == "json":
            try:
                data = json.loads(raw)
            except ValueError as failed:
                raise UiProtocolError(
                    "screenstream: the UI stream sent a JSON snapshot this "
                    "client cannot parse: %s" % failed)
            if not isinstance(data, dict):
                raise UiProtocolError(
                    "screenstream: a JSON snapshot is not an object.")
            screen = data.get("screen") or (0, 0)
            if len(screen) != 2:
                raise UiProtocolError(
                    "screenstream: a JSON snapshot's screen is not "
                    "[width, height].")
            root = _json_node(data.get("root"))
            tree = root
            snapshot = cls(
                device_ns=header.device_ns,
                event_time_ms=header.event_time_ms,
                revision=header.revision,
                format=fmt,
                raw=raw,
                tree=tree,
                v=int(data.get("v", 1)),
                screen=(int(screen[0]), int(screen[1])),
                rotation=int(data.get("rotation", 0)),
                package=data.get("package", ""),
                window=data.get("window", ""),
                root=root,
            )
        elif fmt == "xml":
            try:
                element = ET.fromstring(raw)
            except ET.ParseError as failed:
                raise UiProtocolError(
                    "screenstream: the UI stream sent XML this client cannot "
                    "parse: %s" % failed)
            snapshot = cls(
                device_ns=header.device_ns,
                event_time_ms=header.event_time_ms,
                revision=header.revision,
                format=fmt,
                raw=raw,
                tree=element,
                rotation=int(element.get("rotation", "0") or 0),
                root=_xml_root(element),
            )
        else:
            lines = tuple(raw.decode("utf-8").splitlines())
            snapshot = cls(
                device_ns=header.device_ns,
                event_time_ms=header.event_time_ms,
                revision=header.revision,
                format=fmt,
                raw=raw,
                tree=lines,
            )
        return snapshot


@dataclass(frozen=True)
class Event:
    """One accessibility event, exactly the ``events.ndjson`` record.

    ``snapshot`` is the revision the event caused, or None when the burst was
    coalesced into a later read. ``change_types`` is the payload's
    ``content_change_types``; :attr:`content_change_types` is an alias.
    """

    device_ns: int
    event_time_ms: int
    type: int
    type_name: str
    package: str
    cls: str
    change_types: Tuple[str, ...]
    window_id: int
    snapshot: Optional[int]
    v: int = 1
    n: int = 0
    raw: bytes = b""

    @property
    def content_change_types(self) -> Tuple[str, ...]:
        return self.change_types

    @property
    def revision(self) -> int:
        """The snapshot revision, or 0 when the event caused none (wire shape)."""
        return 0 if self.snapshot is None else self.snapshot

    @classmethod
    def from_payload(cls, header: Header, payload: bytes) -> "Event":
        try:
            data = json.loads(payload)
        except ValueError as failed:
            raise UiProtocolError(
                "screenstream: the UI stream sent an event this client cannot "
                "parse: %s" % failed)
        if not isinstance(data, dict):
            raise UiProtocolError(
                "screenstream: an event payload is not a JSON object.")
        if "snapshot" in data:
            revision = data["snapshot"]
        else:
            revision = header.revision if header.revision else None
        changes = data.get("content_change_types")
        if changes is None:
            changes = data.get("change_types")
        return cls(
            device_ns=int(data.get("device_ns", header.device_ns)),
            event_time_ms=int(data.get("event_time_ms", header.event_time_ms)),
            type=int(data.get("type", header.type)),
            type_name=data.get("type_name", "TYPE_UNKNOWN"),
            package=data.get("package", ""),
            cls=data.get("class", ""),
            change_types=tuple(str(change) for change in (changes or ())),
            window_id=int(data.get("window_id", -1)),
            snapshot=None if revision is None else int(revision),
            v=int(data.get("v", 1)),
            n=int(data.get("n", 0)),
            raw=payload,
        )


def _expired(deadline: Optional[float]) -> bool:
    return deadline is not None and time.monotonic() >= deadline


class UiStream:
    """A reconnecting, iterating consumer of the live UI stream.

    ``format`` is the snapshot format to yield (``json``, ``xml`` or ``text``);
    the server may send more than one, and the others are skipped. Events are
    always yielded. A dropped connection is retried; a wrong magic or major
    version is fatal, and a frame carrying an unknown flag bit is skipped
    rather than read as a known message.

    A snapshot whose revision is not newer than the last yielded one is
    skipped, including the attach snapshot after a reconnect. Events may carry
    a ``snapshot`` revision or None; they do not change the revision check.

    ``connect_timeout`` is how long the first connection may take.
    ``read_timeout`` is the socket timeout used to notice a closed stream and
    to let ``close()`` stop a blocked reader; a timeout with no bytes is not an
    error. ``reconnect_delay`` is the pause between attempts.
    """

    def __init__(self, host: str = "127.0.0.1", port: int = 7102,
                 format: str = "json", *, connect_timeout: float = 10.0,
                 read_timeout: float = 1.0, reconnect_delay: float = 0.2,
                 reconnect: bool = True):
        if format not in FORMATS:
            raise ValueError(
                "unknown UI format %r; choose json, xml or text." % (format,))
        self.host = host
        self.port = int(port)
        self.format = format
        self.format_code = FORMATS[format]
        self.connect_timeout = connect_timeout
        self.read_timeout = read_timeout
        self.reconnect_delay = max(0.0, reconnect_delay)
        self.reconnect = reconnect
        self._sock = None
        self._closed = False
        self._ever_connected = False
        self._last_revision = None
        self.reconnects = 0
        self.drops = 0
        self.skipped = 0
        self.snapshots = 0
        self.events = 0

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "UiStream":
        self._ensure_socket(None)
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        self._closed = True
        self._close_socket()

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def last_revision(self):
        """The newest snapshot revision yielded, or None."""
        return self._last_revision

    def _close_socket(self) -> None:
        sock, self._sock = self._sock, None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _ensure_socket(self, deadline: Optional[float]) -> bool:
        if self._sock is not None:
            return True
        if self._closed:
            return False
        # The very first connection has its own budget; a reconnect shares the
        # caller's deadline (or retries forever when there is none).
        limit = deadline
        if not self._ever_connected and self.connect_timeout is not None:
            first = time.monotonic() + max(0.0, self.connect_timeout)
            limit = first if limit is None else min(first, limit)
        last_error = None
        while not self._closed:
            if _expired(limit):
                if not self._ever_connected:
                    raise UiConnectionError(
                        "screenstream: cannot reach the UI stream at %s:%d "
                        "(%s)." % (self.host, self.port, last_error))
                return False
            wait = self.reconnect_delay
            if limit is not None:
                wait = min(wait, max(0.0, limit - time.monotonic()))
            try:
                sock = socket.create_connection(
                    (self.host, self.port),
                    timeout=max(0.1, min(5.0, wait or 5.0)))
            except OSError as failed:
                last_error = failed
                if wait <= 0:
                    wait = 0.02
                time.sleep(wait)
                continue
            sock.settimeout(self.read_timeout)
            self._sock = sock
            self._ever_connected = True
            return True
        return False

    # -- reading -----------------------------------------------------------

    def _recv_exact(self, size: int, what: str, *, quiet: bool = False,
                    clean: bool = False) -> bytes:
        data = bytearray(size)
        view = memoryview(data)
        got = 0
        while got < size:
            try:
                chunk = self._sock.recv_into(view[got:], size - got)
            except socket.timeout:
                if quiet and got == 0:
                    raise _Quiet()
                raise TruncatedFrame(
                    "screenstream: a truncated UI frame (%d of %d bytes of "
                    "%s)." % (got, size, what))
            except OSError as failed:
                if self._closed:
                    raise UiConnectionClosed(
                        "screenstream: the UI stream was closed.")
                raise UiConnectionClosed(
                    "screenstream: the UI stream failed (%s)." % failed)
            if chunk <= 0:
                if clean and got == 0:
                    raise UiConnectionClosed(
                        "screenstream: the UI stream closed.")
                raise TruncatedFrame(
                    "screenstream: a truncated UI frame (%d of %d bytes of "
                    "%s)." % (got, size, what))
            got += chunk
        return bytes(data)

    def _read_message(self):
        try:
            first = self._recv_exact(8, "a UI frame header", quiet=True,
                                     clean=True)
        except _Quiet:
            return None
        magic, version, flags = struct.unpack(">4sHH", first)
        if magic != MAGIC:
            raise UiProtocolError(
                "screenstream: not a UI frame (magic %r); expected %r."
                % (magic, MAGIC))
        if version != VERSION:
            raise UiProtocolError(
                "screenstream: the UI stream speaks version %d, and this "
                "client understands version %d; upgrade the client or the "
                "app." % (version, VERSION))
        rest = self._recv_exact(36, "a UI frame header")
        device_ns, event_time_ms, revision, fmt, kind, length = \
            struct.unpack(">QQQIII", rest)
        if length > MAX_PAYLOAD_BYTES:
            raise UiProtocolError(
                "screenstream: refusing a %d-byte UI payload." % length)
        payload = (self._recv_exact(length, "a UI frame payload")
                   if length else b"")
        header = Header(version, flags, device_ns, event_time_ms, revision,
                        fmt, kind, length)
        if header.unknown_flags:
            # A newer message kind this client can ignore: consume it whole,
            # keep the connection, and read the next one.
            return _SKIP
        if header.snapshot and header.event:
            raise UiProtocolError(
                "screenstream: a UI frame is both a snapshot and an event.")
        if header.snapshot:
            if header.format == FORMAT_EVENT_JSON:
                raise UiProtocolError(
                    "screenstream: a snapshot cannot have the event-json "
                    "format.")
            if header.format != self.format_code:
                return _SKIP
            return Snapshot.from_payload(header, payload)
        if header.event:
            return Event.from_payload(header, payload)
        raise UiProtocolError(
            "screenstream: a UI frame has neither the snapshot nor the event "
            "flag.")

    def _next(self, deadline: Optional[float]):
        while not self._closed:
            if _expired(deadline):
                return None
            if not self._ensure_socket(deadline):
                return None
            try:
                message = self._read_message()
            except UiProtocolError:
                self._close_socket()
                raise
            except UiConnectionClosed:
                self._close_socket()
                self.drops += 1
                if not self.reconnect:
                    # A direct read sees the specific error; the iterator below
                    # treats the same close as the end of the stream.
                    raise
                if _expired(deadline):
                    return None
                self.reconnects += 1
                continue
            if message is None:
                if _expired(deadline):
                    return None
                continue
            if message is _SKIP:
                self.skipped += 1
                continue
            if isinstance(message, Snapshot):
                if (self._last_revision is not None
                        and message.revision <= self._last_revision):
                    self.skipped += 1
                    continue
                self._last_revision = message.revision
                self.snapshots += 1
                return message
            self.events += 1
            return message
        return None

    def read(self, timeout: Optional[float] = None):
        """Reads one snapshot or event, reconnecting if the source dropped.

        Returns None when ``timeout`` passes with nothing newer. An unknown
        major version raises :class:`UiProtocolError`; a truncated frame is
        retried, as a clean close is.
        """
        deadline = (None if timeout is None
                    else time.monotonic() + max(0.0, timeout))
        return self._next(deadline)

    def messages(self, timeout: Optional[float] = None):
        """Yields snapshots and events until closed or ``timeout`` passes."""
        deadline = (None if timeout is None
                    else time.monotonic() + max(0.0, timeout))
        while not self._closed:
            try:
                message = self._next(deadline)
            except UiConnectionClosed:
                return
            if message is None:
                return
            yield message

    def __iter__(self):
        return self

    def __next__(self):
        try:
            message = self._next(None)
        except UiConnectionClosed:
            raise StopIteration
        if message is None:
            raise StopIteration
        return message
