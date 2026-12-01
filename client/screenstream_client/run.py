"""One screenstream run: start, record, mark, act, stop and restore.

This is the host-side glue every phone end-to-end suite would otherwise write
for itself. It is deliberately a thin composition over the control calls in
:mod:`screenstream_client.control` and the frame sidecar in
:mod:`screenstream_client.timeline`, not a second encoder or gesture engine::

    from pathlib import Path
    from screenstream_client.run import Run

    with Run(serial="emulator-5554", out=Path("tests/out/run-1"),
             apk="out/screenstream-app.apk",
             version="0.4.0", sha256="525f...") as run:
        run.start()
        run.mark("install-done")
        run.sequence("tap-text Continue", "wait-change 5000")
        run.stop()

The run directory has one shape, whatever the suite::

    run.json                 the contract: version, SHA, serial, clock, marks,
                             gestures, artifacts and what was restored
    screen.mp4               the MP4 the app wrote and finalised
    screen.frames.csv        its frame sidecar (device_ns -> file pts)
    index.csv                the UI recording's index
    events.ndjson            the UI recording's events
    ui-NNNNN.json            the UI recording's snapshots
    latest.json              the newest snapshot, as the app writes it
    actions.jsonl            the UI recorder's gesture log, when it exists
    snapshot-NN.json         one-shot snapshots from :meth:`Run.snapshot`
    frames/<mark>.png        frames extracted by :meth:`Run.mark_frame`
    run.json's ``restore``   what the app-op and accessibility settings were,
                             and that they were put back

There is no second clock. A mark carries the control reply's ``device_ns``
unchanged; its position in the recording is ``device_ns - recording_from_ns``.
:meth:`Run.mark_frame` extracts that picture with ffmpeg, or
:meth:`Run.offset_at` exposes the same offset for a caller's extractor.

The APK is pinned by SHA-256. ``start`` installs that exact file (``install
-r``) and then checks the installed ``versionName``. A different file is a
different program; the helper refuses one it was not written against rather
than recording a build the run did not name.

Restore is unconditional. ``__exit__`` finalises what can be finalised, pulls
the artifacts that exist, puts the projection app-op and the accessibility
settings back to the values read before the run, and writes ``run.json`` even
when the body raised. A crashed suite therefore still leaves the playable MP4
and the index behind; a process killed with SIGKILL cannot run that teardown,
and the MP4 is fragmented so the bytes already on the phone still play.

One run can span processes. ``start`` writes ``run.json``; another process
resumes it with :meth:`Run.attach` and may call ``mark``, the gesture methods
and ``stop``; a third process can attach and stop again, which is a no-op
because the document says the run is already closed::

    # process 1
    Run(out=out, ...).start()
    # process 2
    run = Run.attach(out)
    run.mark("check:1")
    run.stop()

``attach`` reads only the documented fields; it does not install, launch or
grant anything. The record's pin, clock and open/closed state are the contract,
and a document this client cannot resume raises :class:`RunStateError` naming
the field or the newer contract version.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .control import ControlError, Reply, parse_result
from .timeline import FramePoint, FrameTimeline, read_timeline

PACKAGE = "io.github.mbanucu.screenstream.app"
ACTIVITY = PACKAGE + "/io.github.mbanucu.screenstream.ScreenStreamActivity"
SERVICE = PACKAGE + "/io.github.mbanucu.screenstream.ui.UiService"
AUTHORITY = "content://io.github.mbanucu.screenstream.control"
#: Android 13 gates accessibility services of sideloaded apps behind this op.
RESTRICTED_OP = "ACCESS_RESTRICTED_SETTINGS"

#: The 0.4.0 APK the client speaks. A caller may pass its own path/version/SHA,
#: but the defaults are a pin, not a suggestion.
PINNED_VERSION = "0.4.0"
PINNED_SHA256 = "525f6f39759dc0bc3048f1056410a897f02876a3cd7ff3c115e41cc1d6d92a8c"
DEFAULT_APK = "out/screenstream-app.apk"

#: ``start`` asks the kernel for ephemeral raw/encoded ports and half-size
#: frames, like the reference harness: a phone on the far side of adb cannot
#: ship 18 MB a frame over a wireless link.
DEFAULT_SCALE = 2

_ARTIFACT_EXT = {"json": "json", "xml": "xml", "text": "txt"}

#: Play Protect's install-time dialog is device UI, not an adb reply: the
#: install waits for an answer and only the timeout says anything is wrong.
_VERIFIER = "verifier_verify_adb_installs"
_PLAY_PROTECT_PACKAGE = "com.android.vending"
_PLAY_PROTECT_PROMPT = "Send app for a security check?"
_PLAY_PROTECT_DISMISS = "Don't send"
_BOUNDS = re.compile(r"^\[(-?[0-9]+),(-?[0-9]+)\]\[(-?[0-9]+),(-?[0-9]+)\]$")

#: The ``run.json`` contract this client writes and can resume. An older
#: document without the key is legacy; a newer one is refused by name.
RUN_CONTRACT = 1

#: The fields :meth:`Run.attach` needs to mark, act and stop again. Everything
#: else in ``run.json`` is informational and survives a resume untouched.
RUN_REQUIRED = (
    "source", "version", "apk", "apk_sha256", "serial", "state", "record",
    "ui_record", "recording_from_ns", "marks", "gestures", "snapshots",
    "artifacts", "restore", "errors",
)

_RUN_OPEN = ("starting", "running")
_RUN_CLOSED = ("stopped", "failed")


class RunError(RuntimeError):
    """The run could not be started, recorded or stopped."""


class RunStateError(RunError):
    """A ``run.json`` this client cannot resume, naming the field or version."""


class PinError(RunError):
    """The APK file or the installed package is not the pinned program."""


class DeviceError(RunError):
    """A device command failed or a control reply reported a failure."""


class _CommandTimeout(DeviceError):
    """An adb command did not finish before the client's timeout."""


class GestureError(RunError):
    """A gesture was refused or a step failed; the action is in ``action``."""

    def __init__(self, message: str, action: "Action"):
        super().__init__(message)
        self.action = action


class FrameError(RunError):
    """A mark cannot be located in the recording."""

    def __init__(self, message: str, ref: "FrameRef | None" = None):
        super().__init__(message)
        self.ref = ref


@dataclass(frozen=True)
class Mark:
    """One milestone on the device clock, written to ``run.json``."""

    name: str
    device_ns: int
    offset_ns: int | None
    revision: int | None = None
    n: int | None = None
    at: str = ""
    note: str = ""
    frame: str | None = None

    @property
    def offset_s(self) -> float | None:
        return None if self.offset_ns is None else self.offset_ns / 1e9


@dataclass(frozen=True)
class Action:
    """One gesture and the control reply that carried its outcome."""

    method: str
    instruction: str
    result: int | None
    state: str = ""
    device_ns: int | None = None
    revision: int | None = None
    steps: int | None = None
    step: int | None = None
    why: str = ""
    at: str = ""
    fields: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class FrameRef:
    """A mark's position in the recording, and the sidecar frame nearest it."""

    device_ns: int
    offset_ns: int
    number: int | None = None
    pts_ms: int | None = None

    @property
    def offset_s(self) -> float:
        return self.offset_ns / 1e9

    @property
    def file_seconds(self) -> float:
        """The sidecar's exact file time when there is one, else the offset."""
        return self.pts_ms / 1000 if self.pts_ms is not None else self.offset_s


@dataclass(frozen=True)
class _InstallScreen:
    """The window and hierarchy collected after a stalled install."""

    attempt: int
    window: str
    window_path: Path
    ui: str
    ui_path: Path
    problems: tuple[str, ...] = ()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace(
        "+00:00", "Z")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _int_or_none(value: Any) -> int | None:
    if value is None:
        return None
    text = str(value).strip()
    if not text or not text.lstrip("-").isdigit():
        return None
    try:
        return int(text)
    except ValueError:
        return None


def _result_text(done: subprocess.CompletedProcess) -> str:
    return ((done.stdout or "") + (done.stderr or "")).strip()


class Run:
    """One screenstream lifecycle over a serial and a run directory.

    ``serial`` is the caller's choice; ``None`` means adb's own default device.
    The helper never lists devices and never picks one by itself.

    ``record`` starts and finalises an MP4. ``ui_record`` enables the
    accessibility service for the run, starts the UI recorder, and restores the
    two secure settings afterwards; a mark is a ``ui_marker`` control call and
    therefore needs ``ui_record=True``.

    ``apk``, ``version`` and ``sha256`` are the pin. The defaults name the
    0.4.0 release APK that ``build.sh apk`` writes. ``adb`` is a command name or
    an argv prefix, which is how the fake-adb tests drive the same code.
    """

    def __init__(
        self,
        *,
        out: str | os.PathLike[str],
        serial: str | None = None,
        apk: str | os.PathLike[str] | None = None,
        version: str = PINNED_VERSION,
        sha256: str = PINNED_SHA256,
        record: bool = True,
        ui_record: bool = True,
        ui: bool | None = None,
        scale: int = DEFAULT_SCALE,
        adb: str | Sequence[str] | None = None,
        timeout: float = 20.0,
        poll: float = 0.5,
        uninstall: bool = False,
    ) -> None:
        if ui is not None:
            # The issue's spelling is `ui=True`; `ui_record` is the field the
            # control surface uses, and both name the same switch.
            ui_record = bool(ui)
        self.out = Path(out)
        self.serial = serial
        self.apk = Path(apk) if apk is not None else Path(
            os.environ.get("SCREENSTREAM_APK", DEFAULT_APK))
        self.version = str(version)
        self.sha256 = str(sha256).lower()
        self.record = bool(record)
        self.ui_record = bool(ui_record)
        self.scale = max(1, int(scale))
        self.timeout = max(0.1, float(timeout))
        self.poll = max(0.01, float(poll))
        self.uninstall = bool(uninstall)

        if adb is None:
            prefix: list[str] = ["adb"]
        elif isinstance(adb, (str, os.PathLike)):
            prefix = [os.fspath(adb)]
        else:
            prefix = [os.fspath(part) for part in adb]
        self._adb_prefix = prefix

        self._run: dict[str, Any] = {}
        self._started = False
        self._stopped = False
        self._stopping = False
        self._touched_device = False
        self._installed_by_us = False
        self._was_installed = False
        self._digest = ""

        self._recording_started = False
        self._ui_record_started = False
        self._recording_from_ns: int | None = None
        self._recorded_ms: int | None = None
        self._remote_recording: str | None = None
        self._remote_ui: str | None = None
        self._timeline: FrameTimeline | None = None

        self._marks: list[dict[str, Any]] = []
        self._gestures: list[dict[str, Any]] = []
        self._snapshots: list[dict[str, Any]] = []
        self._snapshot_n = 0
        self._errors: list[str] = []

    @classmethod
    def attach(
        cls,
        out: str | os.PathLike[str],
        *,
        serial: str | None = None,
        adb: str | Sequence[str] | None = None,
        timeout: float = 20.0,
        poll: float = 0.5,
    ) -> "Run":
        """Resume the run whose ``run.json`` is in ``out``.

        The returned object has the same ``mark``, gesture, ``snapshot`` and
        ``stop`` methods as the one that wrote the document, and no private
        field has to be assigned by the caller. ``serial`` overrides the serial
        recorded in the document; an empty or ``None`` value keeps it.

        ``attach`` reads state, it does not install, start or grant. A document
        this client cannot resume raises :class:`RunStateError` naming the
        missing field, the malformed value or a newer contract version.
        """
        directory = Path(out)
        path = directory / "run.json"
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise RunStateError(
                "no run.json in %s; `capture start` or Run.start() writes it"
                % directory) from None
        except OSError as failed:
            raise RunStateError(
                "the run.json in %s is unreadable: %s" % (directory, failed)
            ) from None
        try:
            document = json.loads(text)
        except ValueError as failed:
            raise RunStateError(
                "the run.json in %s is not JSON: %s" % (directory, failed)
            ) from None
        if not isinstance(document, dict):
            raise RunStateError(
                "the run.json in %s is not an object" % directory)

        contract = document.get("contract")
        if contract is not None:
            if not isinstance(contract, int) or isinstance(contract, bool):
                raise RunStateError(
                    "the run.json in %s has contract %r, not an integer"
                    % (directory, contract))
            if contract > RUN_CONTRACT:
                raise RunStateError(
                    "the run.json in %s has contract %d, newer than this "
                    "client's %d; upgrade screenstream-client"
                    % (directory, contract, RUN_CONTRACT))

        missing = [key for key in RUN_REQUIRED if key not in document]
        if missing:
            raise RunStateError(
                "the run.json in %s is missing %s; it was not written by a "
                "client this one can resume"
                % (directory, ", ".join(missing)))
        for key in ("version", "apk", "apk_sha256"):
            if not isinstance(document[key], str) or not document[key]:
                raise RunStateError(
                    "the run.json in %s has an empty %s" % (directory, key))
        if document["source"] != "screenstream":
            raise RunStateError(
                "the run.json in %s names source %r, not screenstream"
                % (directory, document["source"]))
        state = document["state"]
        if state not in _RUN_OPEN + _RUN_CLOSED:
            raise RunStateError(
                "the run.json in %s has state %r, not one of %s"
                % (directory, state, ", ".join(_RUN_OPEN + _RUN_CLOSED)))
        for key in ("marks", "gestures", "snapshots"):
            if not isinstance(document[key], list):
                raise RunStateError(
                    "the run.json in %s has %s %r, not a list"
                    % (directory, key, document[key]))
        for key in ("artifacts", "restore"):
            if not isinstance(document[key], dict):
                raise RunStateError(
                    "the run.json in %s has %s %r, not an object"
                    % (directory, key, document[key]))

        run = cls(
            out=directory,
            serial=serial or document["serial"],
            apk=document["apk"],
            version=document["version"],
            sha256=document["apk_sha256"],
            record=bool(document["record"]),
            ui_record=bool(document["ui_record"]),
            adb=adb,
            timeout=timeout,
            poll=poll,
        )
        run._adopt_document(document, open=state in _RUN_OPEN)
        return run

    def _adopt_document(self, document: dict[str, Any], *, open: bool) -> None:
        """Restore this object's bookkeeping from one validated document."""
        self._run = document
        self._started = open
        self._stopped = not open
        self._stopping = False
        self._touched_device = open
        self._installed_by_us = False
        self._was_installed = True
        self._digest = str(document.get("apk_sha256") or "")
        self._recording_started = (
            bool(document.get("record"))
            and document.get("recording_from_ns") is not None)
        self._ui_record_started = bool(document.get("ui_record")) and open
        self._recording_from_ns = _int_or_none(
            document.get("recording_from_ns"))
        self._recorded_ms = _int_or_none(document.get("duration_ms"))
        self._remote_recording = None
        self._remote_ui = None
        self._timeline = None
        self._marks = [dict(item) for item in document.get("marks") or []]
        self._gestures = [dict(item) for item in document.get("gestures") or []]
        self._snapshots = [
            dict(item) for item in document.get("snapshots") or []]
        self._snapshot_n = len(self._snapshots)
        self._errors = list(document.get("errors") or [])

    # -- lifecycle ---------------------------------------------------------

    def __enter__(self) -> "Run":
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        body_failed = exc is not None
        if body_failed:
            self._note_error("body: %s: %s" % (exc_type.__name__, exc))
        try:
            self.stop(raise_errors=not body_failed)
        except BaseException as failed:  # noqa: BLE001 - never mask the body
            if body_failed:
                self._note_error("teardown: %s" % failed)
                if self._run:
                    self._run["state"] = "failed"
                    self._write_run()
            else:
                raise
        if body_failed and self._run:
            self._run["state"] = "failed"
            self._write_run()
        return False

    @property
    def run(self) -> Mapping[str, Any]:
        """The live ``run.json`` document (a copy-on-read would hide updates)."""
        return self._run

    @property
    def recording_from_ns(self) -> int | None:
        return self._recording_from_ns

    @property
    def marks(self) -> list[dict[str, Any]]:
        return list(self._marks)

    def start(self) -> "Run":
        """Install the pinned APK, grant, launch, record and open the UI run."""
        if self._started:
            raise RunError("this Run is already started")
        self._stopped = False
        self._stopping = False
        self._errors = []
        self._run = self._base_run()
        self._write_run()
        self._run["state"] = "starting"
        try:
            self._digest = self._check_pin()
            self._run["apk_sha256"] = self._digest
            self._touched_device = True
            self._install()
            self._enable_appop()
            if self.ui_record:
                self._enable_accessibility()
            self._start_capture()
            if self.record:
                self.record_start()
            if self.ui_record:
                self._start_ui_record()
            self._started = True
            self._run["state"] = "running"
            self._write_run()
        except BaseException as failed:  # noqa: BLE001 - KeyboardInterrupt too
            self._run["state"] = "failed"
            self._note_error("start: %s" % failed)
            self._write_run()
            try:
                self.stop(raise_errors=False)
            except BaseException:  # noqa: BLE001 - the start error is the one
                pass
            self._run["state"] = "failed"
            self._write_run()
            raise
        return self

    def stop(self, *, raise_errors: bool = True) -> "Run":
        """Finalise the MP4, stop the UI recorder, pull and restore.

        Every step is attempted even when an earlier one failed, so the app-op
        and the accessibility settings are put back on the path a crashed body
        takes too. ``run.json`` is written in ``finally``.
        """
        if self._stopping:
            return self
        if self._stopped:
            return self
        if not self._run:
            # Nothing was started, so there is no phone state to put back and
            # no run index to write. `with Run(...):` that never called start
            # is a no-op, not an empty `run.json`.
            self._stopped = True
            return self
        self._stopping = True
        try:
            if self._ui_record_started:
                self._stop_ui_record()
            if self._recording_started:
                self._finalise_recording()
            if self._started:
                self._stop_capture()
            self._restore_appop()
            if self.ui_record:
                self._restore_accessibility()
                self._restore_restricted_settings()
            if self.uninstall:
                self._uninstall()
            self._started = False
            self._stopped = True
            self._run["stopped"] = _now()
            if self._run.get("state") != "failed":
                self._run["state"] = "failed" if self._errors else "stopped"
        finally:
            self._stopping = False
            self._run["errors"] = list(self._errors)
            self._run["restore"]["restored_at"] = (
                _now() if self._touched_device else None)
            self._write_run()
        if self._errors and raise_errors:
            raise RunError("; ".join(self._errors))
        return self

    # -- recording and marks ----------------------------------------------

    def record_start(self) -> Reply:
        """Start the MP4 and return the control reply that fixes its clock.

        The reply carries ``recording_from_ns`` once the first frame is in the
        file. A slow encoder can answer ``unknown`` first; the helper then
        polls ``status`` until the base is known, because a mark without a base
        is not a position in the recording.
        """
        if not self.record:
            raise RunError("this Run was created with record=False")
        reply = self._require(self._call("record"), "record")
        remote = reply.fields.get("recording", "")
        base = _int_or_none(reply.fields.get("recording_from_ns"))
        if base is None or base <= 0:
            base = self._wait_recording_base()
        self._recording_started = True
        self._recording_from_ns = base
        self._remote_recording = remote if remote not in ("", "-") else None
        self._recorded_ms = _int_or_none(reply.fields.get("recorded_ms"))
        self._run["recording_from_ns"] = base
        self._run["recording_from_ns_initial"] = base
        self._write_run()
        return reply

    def mark(self, name: str, *, note: str = "") -> Mark:
        """Put ``name`` on the recording's own clock with one control call.

        The reply's ``device_ns`` is stored unchanged; ``offset_ns`` is
        ``device_ns - recording_from_ns``. No host time is involved.
        """
        if not self._started:
            raise RunError("mark before start")
        if not self.ui_record:
            raise RunError(
                "mark needs ui_record=True: ui_marker is the control call that "
                "reads the device clock, and it only answers while a UI "
                "recording is open")
        reply = self._require(self._call("ui_marker"), "ui_marker")
        device_ns = _int_or_none(reply.fields.get("device_ns"))
        if device_ns is None:
            raise DeviceError("ui_marker did not return device_ns: %s"
                              % reply.data.strip())
        base = self._recording_from_ns
        offset = device_ns - base if base is not None else None
        record = {
            "name": str(name),
            "device_ns": device_ns,
            "offset_ns": offset,
            "offset_ms": None if offset is None else offset / 1e6,
            "revision": _int_or_none(reply.fields.get("revision")),
            "n": _int_or_none(reply.fields.get("n")),
            "at": _now(),
            "note": note,
            "frame": None,
        }
        self._marks.append(record)
        self._run["marks"] = [dict(mark) for mark in self._marks]
        self._write_run()
        return Mark(
            name=str(name),
            device_ns=device_ns,
            offset_ns=offset,
            revision=record["revision"],
            n=record["n"],
            at=record["at"],
            note=note,
        )

    # -- actions -----------------------------------------------------------

    def sequence(self, *instructions: str | Iterable[str]) -> Action:
        """Run one capture-app script, or several instructions, in one call."""
        if len(instructions) == 1 and not isinstance(instructions[0], str):
            items = [str(item) for item in instructions[0]]  # type: ignore[arg-type]
        else:
            items = [str(item) for item in instructions]
        script = "; ".join(item.strip().rstrip(";") for item in items if item.strip())
        if not script:
            raise ValueError("sequence needs at least one instruction")
        # `content call --extra` splits the value at each colon on some
        # Android builds (DokeOS 4.2 did it for a journal timestamp), which
        # turns the binding into the `content` usage text. The provider also
        # reads the positional arg, and --arg carries arbitrary colons.
        return self._gesture(
            "ui_sequence", script,
            ["--arg", script])

    def tap(self, x: int, y: int) -> Action:
        """Tap one screen point through ``ui_tap``."""
        instruction = "tap %d %d" % (int(x), int(y))
        return self._gesture(
            "ui_tap", instruction,
            ["--extra", "x:i:%d" % int(x), "--extra", "y:i:%d" % int(y)])

    def swipe(self, x1: int, y1: int, x2: int, y2: int,
              ms: int = 200) -> Action:
        """Swipe one straight line through ``ui_swipe``."""
        instruction = "swipe %d %d %d %d %d" % (
            int(x1), int(y1), int(x2), int(y2), int(ms))
        return self._gesture(
            "ui_swipe", instruction,
            ["--extra", "x1:i:%d" % int(x1),
             "--extra", "y1:i:%d" % int(y1),
             "--extra", "x2:i:%d" % int(x2),
             "--extra", "y2:i:%d" % int(y2),
             "--extra", "ms:i:%d" % int(ms)])

    def tap_id(self, resource_id: str) -> Action:
        """Tap the first node whose resource id matches, by selector."""
        return self.sequence("tap-id " + _token(resource_id))

    def tap_text(self, text: str) -> Action:
        """Tap the first node with exactly this text, by selector."""
        return self.sequence("tap-text " + _token(text))

    def snapshot(self, format: str = "json") -> Path:
        """Write one UI snapshot into the run directory and return its path."""
        if format not in _ARTIFACT_EXT:
            raise ValueError("snapshot format is json, xml or text, not %r"
                             % (format,))
        if not self._started:
            raise RunError("snapshot before start")
        self._snapshot_n += 1
        number = self._snapshot_n
        extension = _ARTIFACT_EXT[format]
        remote_name = "snapshots/snapshot-%02d.%s" % (number, extension)
        reply = self._require(
            self._call(
                "ui",
                "--extra", "format:s:" + format,
                "--extra", "scope:s:app",
                "--extra", "to:s:" + remote_name),
            "ui")
        remote = reply.fields.get("path", "")
        if not remote:
            raise DeviceError("ui did not return a snapshot path: %s"
                              % reply.data.strip())
        local = self.out / ("snapshot-%02d.%s" % (number, extension))
        self._pull(remote, local)
        record = {
            "path": local.name,
            "device_ns": _int_or_none(reply.fields.get("device_ns")),
            "revision": _int_or_none(reply.fields.get("revision")),
            "format": format,
            "bytes": _int_or_none(reply.fields.get("bytes")),
        }
        self._snapshots.append(record)
        self._run["snapshots"] = [dict(item) for item in self._snapshots]
        self._run["artifacts"]["snapshots"] = [
            item["path"] for item in self._snapshots]
        self._write_run()
        return local

    # -- frames ------------------------------------------------------------

    def offset_at(self, name_or_ns: str | int | Mark | Mapping[str, Any]) -> FrameRef:
        """The mark's offset in the recording, with its sidecar frame if any."""
        device_ns = self._device_ns(name_or_ns)
        base = self._recording_from_ns
        if base is None:
            raise FrameError(
                "this run has no recording_from_ns; start a recording or use "
                "the device_ns directly")
        offset = device_ns - base
        timeline = self._timeline
        if timeline is None:
            sidecar = self.out / "screen.frames.csv"
            if sidecar.is_file():
                try:
                    timeline = read_timeline(sidecar)
                except ValueError as failed:
                    raise FrameError(
                        "the frame sidecar is unreadable: %s" % failed)
        point: FramePoint | None = None
        if timeline is not None:
            point = timeline.nearest(device_ns)
        return FrameRef(
            device_ns=device_ns,
            offset_ns=offset,
            number=None if point is None else point.number,
            pts_ms=None if point is None else point.pts_ms,
        )

    def frame_at(self, name_or_ns: str | int | Mark | Mapping[str, Any],
                 path: str | os.PathLike[str] | None = None) -> Path:
        """Extract the frame at a mark; see :meth:`mark_frame`."""
        return self.mark_frame(name_or_ns, path=path)

    def mark_frame(self, mark: str | int | Mark | Mapping[str, Any],
                   path: str | os.PathLike[str] | None = None) -> Path:
        """Extract one frame with ffmpeg and record it on the mark.

        The picture is selected by the sidecar's file time when one was
        pulled, otherwise by ``device_ns - recording_from_ns``. If ffmpeg is
        missing the :class:`FrameError` carries the same :class:`FrameRef`, so
        a caller can use its own extractor instead of guessing.
        """
        ref = self.offset_at(mark)  # type: ignore[arg-type]
        name = _mark_name(mark)
        mp4 = self.out / "screen.mp4"
        if not mp4.is_file():
            raise FrameError("there is no screen.mp4 in %s" % self.out, ref)
        if path is None:
            destination = self.out / "frames" / (_safe(name) + ".png")
        else:
            destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        ffmpeg = os.environ.get("SCREENSTREAM_FFMPEG") or shutil.which("ffmpeg")
        if not ffmpeg:
            raise FrameError(
                "no ffmpeg; the frame is at file time %.6f s"
                % ref.file_seconds, ref)
        done = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error",
             "-ss", "%.6f" % ref.file_seconds,
             "-i", str(mp4), "-frames:v", "1", "-y", str(destination)],
            capture_output=True, text=True)
        if done.returncode != 0 or not destination.is_file():
            raise FrameError(
                "ffmpeg could not extract %.6f s: %s"
                % (ref.file_seconds, _result_text(done)[-800:]), ref)
        self._remember_frame(name, destination)
        return destination

    def _remember_frame(self, name: str, destination: Path) -> None:
        try:
            relative = str(destination.relative_to(self.out))
        except ValueError:
            relative = str(destination)
        if isinstance(name, str):
            for record in self._marks:
                if record.get("name") == name:
                    record["frame"] = relative
        self._run["marks"] = [dict(item) for item in self._marks]
        self._write_run()

    def _device_ns(self, name_or_ns: str | int | Mark | Mapping[str, Any]) -> int:
        if isinstance(name_or_ns, Mark):
            return name_or_ns.device_ns
        if isinstance(name_or_ns, bool):
            raise FrameError("a bool is not a device_ns")
        if isinstance(name_or_ns, int):
            return name_or_ns
        if isinstance(name_or_ns, Mapping):
            found = _int_or_none(name_or_ns.get("device_ns"))
            if found is not None:
                return found
            if name_or_ns.get("name") is not None:
                return self._device_ns(str(name_or_ns["name"]))
        if isinstance(name_or_ns, str):
            for record in self._marks:
                if record.get("name") == name_or_ns:
                    return int(record["device_ns"])
            found = _int_or_none(name_or_ns)
            if found is not None:
                return found
        raise FrameError("no mark named %r and not a device_ns" % (name_or_ns,))

    # -- adb and control ---------------------------------------------------

    def _argv(self, *args: str) -> list[str]:
        argv = list(self._adb_prefix)
        if self.serial:
            argv += ["-s", self.serial]
        argv += list(args)
        return argv

    def _exec(self, *args: str) -> subprocess.CompletedProcess:
        argv = self._argv(*args)
        try:
            return subprocess.run(argv, capture_output=True, text=True,
                                  timeout=max(10.0, self.timeout * 3))
        except FileNotFoundError as failed:
            raise DeviceError("cannot run %s: %s" % (shlex.join(argv), failed))
        except subprocess.TimeoutExpired:
            raise _CommandTimeout("%s timed out" % shlex.join(argv)) from None

    def _shell(self, *args: str) -> subprocess.CompletedProcess:
        # `adb shell a b c` does not preserve a, b and c as argv on the device:
        # adb joins everything after `shell` into one string and the device's
        # `sh -c` tokenises it again. A ui_sequence script is the case this
        # breaks: its spaces and `;` would become separate shell commands, so
        # only the first instruction reached the provider. Quote every token
        # here and hand adb one string, so both the host argv and the device
        # shell see the same boundaries. `_exec` keeps the real argv for pull,
        # install, exec-out and the other non-shell commands.
        return self._exec("shell", shlex.join(args))

    def _call(self, method: str, *extras: str) -> Reply:
        done = self._shell(
            "content", "call", "--uri", AUTHORITY, "--method", method, *extras)
        if done.returncode != 0:
            raise DeviceError(
                "content call %s failed: %s" % (method, _result_text(done)))
        try:
            return parse_result(done.stdout)
        except ControlError as failed:
            raise DeviceError("content call %s: %s" % (method, failed))

    def _require(self, reply: Reply, method: str) -> Reply:
        if reply.code != 0:
            why = (reply.fields.get("why") or reply.fields.get("error")
                   or reply.data.strip() or "code %d" % reply.code)
            raise DeviceError("%s failed: %s" % (method, why))
        return reply

    def _pull(self, remote: str, local: Path) -> None:
        local.parent.mkdir(parents=True, exist_ok=True)
        done = self._exec("pull", remote, str(local))
        if done.returncode != 0 or not local.exists():
            raise DeviceError("adb pull %s failed: %s"
                              % (remote, _result_text(done)))

    def _pull_dir(self, remote: str, local: Path) -> None:
        local.mkdir(parents=True, exist_ok=True)
        done = self._exec("pull", remote.rstrip("/") + "/.", str(local))
        if done.returncode != 0:
            raise DeviceError("adb pull %s failed: %s"
                              % (remote, _result_text(done)))

    # -- start steps -------------------------------------------------------

    def _base_run(self) -> dict[str, Any]:
        return {
            "source": "screenstream",
            "contract": RUN_CONTRACT,
            "version": self.version,
            "replaced_version": None,
            "apk": str(self.apk.resolve()),
            "apk_sha256": self.sha256,
            "package": PACKAGE,
            "serial": self.serial,
            "started": _now(),
            "stopped": None,
            "state": "starting",
            "record": self.record,
            "ui_record": self.ui_record,
            "recording_from_ns": None,
            "recording_from_ns_initial": None,
            "duration_ms": None,
            "marks": [],
            "gestures": [],
            "snapshots": [],
            "artifacts": {
                "mp4": None,
                "timeline": None,
                "ui": {},
                "snapshots": [],
            },
            "restore": {
                "appop": None,
                "restricted": None,
                "accessibility": None,
                "play_protect": None,
                "uninstalled": False,
                "restored": False,
                "restored_at": None,
            },
            "errors": [],
        }

    def _check_pin(self) -> str:
        if not self.apk.is_file():
            raise PinError(
                "no APK at %s; point apk= at the pinned release APK"
                % self.apk)
        digest = _sha256(self.apk)
        if not self.sha256:
            raise PinError(
                "no pinned sha256; a different file is a different program")
        if digest != self.sha256:
            raise PinError(
                "the APK at %s has sha256 %s, the run pins %s"
                % (self.apk, digest, self.sha256))
        return digest

    def _package_installed(self) -> bool:
        done = self._shell("pm", "path", PACKAGE)
        return "package:" in (done.stdout or "")

    def _installed_version(self) -> str:
        dump = self._shell("dumpsys", "package", PACKAGE)
        return _version_name(_result_text(dump))

    def _install(self) -> None:
        self._was_installed = self._package_installed()
        installed_before = self._installed_version() if self._was_installed else ""
        if installed_before and installed_before != self.version:
            # adb install -r refuses an older versionCode with
            # INSTALL_FAILED_VERSION_DOWNGRADE. The run names this file, so a
            # different installed build is removed rather than allowed to
            # shadow it or fail the run.
            done = self._exec("uninstall", PACKAGE)
            if done.returncode != 0:
                raise DeviceError(
                    "could not remove screenstream %s before installing the "
                    "%s pin: %s"
                    % (installed_before, self.version, _result_text(done)))
            self._run["replaced_version"] = installed_before
            self._write_run()

        # Play Protect's verifier waits for a tap on a dialog adb cannot see.
        # Quiet it for the install and put the exact previous value back even
        # when the install fails; an unset setting is deleted again rather
        # than left at zero.
        previous = self._read_verifier()
        self._run["restore"]["play_protect"] = {
            "previous": "null" if previous is None else previous,
            "set": "0",
            "restored": False,
            "restored_value": None,
            "error": None,
        }
        self._write_run()
        failed: BaseException | None = None
        try:
            self._write_verifier("0")
            self._install_pinned(installed_before)
        except BaseException as raised:  # noqa: BLE001 - restore, then re-raise
            failed = raised
            raise
        finally:
            try:
                self._restore_verifier(previous)
            except DeviceError as restore_failed:
                if failed is None:
                    raise
                self._note_error("restore verifier: %s" % restore_failed)

    def _install_pinned(self, installed_before: str) -> None:
        argv = ("install", "-r", str(self.apk))
        try:
            done = self._exec(*argv)
        except _CommandTimeout:
            screen = self._install_screen(1)
            if not self._tap_play_protect(screen):
                raise DeviceError(self._install_stalled(argv, screen)) from None
            try:
                done = self._exec(*argv)
            except _CommandTimeout:
                screen = self._install_screen(2)
                raise DeviceError(
                    self._install_stalled(argv, screen)) from None
        if done.returncode != 0:
            raise DeviceError(
                "the pinned APK did not install%s: %s"
                % (" over %s" % installed_before if installed_before else "",
                   _result_text(done)))
        self._installed_by_us = not self._was_installed
        dump = self._shell("dumpsys", "package", PACKAGE)
        installed = _version_name(_result_text(dump))
        if installed != self.version:
            raise PinError(
                "the installed package says versionName=%s, the run pins %s"
                % (installed or "unknown", self.version))

    def _read_verifier(self) -> str | None:
        done = self._shell("settings", "get", "global", _VERIFIER)
        if done.returncode != 0:
            raise DeviceError(
                "could not read global %s: %s"
                % (_VERIFIER, _result_text(done)[-400:]))
        value = (done.stdout or "").strip()
        return None if value in ("", "null") else value

    def _write_verifier(self, value: str) -> None:
        done = self._shell("settings", "put", "global", _VERIFIER, value)
        if done.returncode != 0:
            raise DeviceError(
                "could not set global %s=%s: %s"
                % (_VERIFIER, value, _result_text(done)[-400:]))

    def _restore_verifier(self, previous: str | None) -> None:
        record = self._run.get("restore", {}).get("play_protect")
        try:
            if previous is None:
                done = self._shell("settings", "delete", "global", _VERIFIER)
            else:
                done = self._shell(
                    "settings", "put", "global", _VERIFIER, previous)
            if done.returncode != 0:
                raise DeviceError(
                    "could not restore global %s: %s"
                    % (_VERIFIER, _result_text(done)[-400:]))
        except DeviceError as failed:
            if record is not None:
                record["error"] = str(failed)
            self._write_run()
            raise
        if record is not None:
            record["restored"] = True
            record["restored_value"] = (
                "null" if previous is None else previous)
        self._write_run()

    def _install_screen(self, attempt: int) -> _InstallScreen:
        """Collect the window and hierarchy a timed-out install is showing."""
        self.out.mkdir(parents=True, exist_ok=True)
        window_path = self.out / ("install-%d-window.txt" % attempt)
        ui_path = self.out / ("install-%d-ui.xml" % attempt)
        problems: list[str] = []

        window = ""
        try:
            window = _result_text(self._shell("dumpsys", "window"))
        except DeviceError as failed:
            problems.append("dumpsys window: %s" % failed)
        window_path.write_text(
            window + ("\n" if window else ""), encoding="utf-8")

        remote = "/data/local/tmp/screenstream-install-%d.xml" % attempt
        ui = ""
        dumped = None
        try:
            dumped = self._shell("uiautomator", "dump", remote)
            if dumped.returncode != 0:
                problems.append(
                    "uiautomator dump: %s" % _result_text(dumped)[-400:])
            else:
                pulled = self._exec("pull", remote, str(ui_path))
                if pulled.returncode != 0 or not ui_path.is_file():
                    problems.append(
                        "pull %s: %s"
                        % (remote, _result_text(pulled)[-400:]))
                else:
                    ui = ui_path.read_text(
                        encoding="utf-8", errors="replace")
            self._shell("rm", "-f", remote)
        except DeviceError as failed:
            problems.append("uiautomator dump: %s" % failed)
        if ui:
            ui_path.write_text(ui, encoding="utf-8")
        elif dumped is not None and "<hierarchy" in (dumped.stdout or ""):
            # Some adb/device combinations answer on stdout rather than
            # writing the requested path; keep that hierarchy too.
            ui = dumped.stdout
            ui_path.write_text(ui, encoding="utf-8")
        else:
            ui_path.write_text(
                "no uiautomator hierarchy was collected\n", encoding="utf-8")
        return _InstallScreen(
            attempt=attempt,
            window=window,
            window_path=window_path,
            ui=ui,
            ui_path=ui_path,
            problems=tuple(problems),
        )

    def _tap_play_protect(self, screen: _InstallScreen) -> bool:
        """Dismiss the Play Protect prompt by its text-addressed button."""
        # This dialog belongs to Play Store, not to the app's accessibility
        # provider, and it is up before the install finishes. The text node in
        # the dump is the selector; its own bounds decide the point, never a
        # constant.
        combined = screen.window + "\n" + screen.ui
        if _PLAY_PROTECT_PROMPT not in combined:
            return False
        if _PLAY_PROTECT_PACKAGE not in combined:
            return False
        node = _node_by_text(screen.ui, _PLAY_PROTECT_DISMISS)
        if node is None:
            return False
        point = _node_centre(node)
        if point is None:
            return False
        done = self._shell("input", "tap", str(point[0]), str(point[1]))
        if done.returncode != 0:
            raise DeviceError(
                "could not tap %r on the Play Protect dialog: %s; %s"
                % (_PLAY_PROTECT_DISMISS, _result_text(done)[-400:],
                   self._screen_detail(screen)))
        return True

    def _install_stalled(
            self, argv: Sequence[str], screen: _InstallScreen) -> str:
        return "%s timed out; %s" % (
            shlex.join(self._argv(*argv)), self._screen_detail(screen))

    def _screen_detail(self, screen: _InstallScreen) -> str:
        focus = _focused_window(screen.window)
        dialog = _dump_text(screen.ui)
        detail = (
            "focused window: %s; dialog text: %s; dumps: %s, %s"
            % (focus or "no focused window in dumpsys window",
               dialog or "no dialog text in uiautomator dump",
               screen.window_path.name, screen.ui_path.name))
        if screen.problems:
            detail += "; collection problems: " + "; ".join(screen.problems)
        return detail

    def _enable_appop(self) -> None:
        previous = self._read_appop()
        self._run["restore"]["appop"] = {
            "previous": previous,
            "set": "allow",
            "restored": False,
            "restored_values": None,
            "error": None,
        }
        self._write_run()
        for args in (("--uid", PACKAGE, "PROJECT_MEDIA", "allow"),
                     (PACKAGE, "PROJECT_MEDIA", "allow")):
            done = self._shell("appops", "set", *args)
            if done.returncode != 0:
                raise DeviceError(
                    "could not grant the projection app-op: %s"
                    % _result_text(done))

    def _read_appop(self) -> dict[str, str]:
        def one(args: Sequence[str]) -> str:
            done = self._shell("appops", "get", *args)
            return _appop_mode(_result_text(done), done.returncode)
        return {
            "package": one((PACKAGE, "PROJECT_MEDIA")),
            "uid": one(("--uid", PACKAGE, "PROJECT_MEDIA")),
        }

    def _restore_appop(self) -> None:
        record = self._run.get("restore", {}).get("appop")
        if not record:
            return
        failures = []
        previous = record.get("previous") or {}
        for target, mode in previous.items():
            wanted = mode if mode != "unknown" else "default"
            if target == "uid":
                done = self._shell("appops", "set", "--uid", PACKAGE,
                                   "PROJECT_MEDIA", wanted)
            else:
                done = self._shell("appops", "set", PACKAGE,
                                   "PROJECT_MEDIA", wanted)
            if done.returncode != 0:
                failures.append(_result_text(done))
        record["restored_values"] = self._read_appop()
        record["restored"] = not failures
        record["error"] = "; ".join(failures) if failures else None
        self._run["restore"]["restored"] = (
            record["restored"]
            and (self._run["restore"].get("accessibility") is None
                 or self._run["restore"]["accessibility"].get("restored", False)))
        self._write_run()

    def _enable_restricted_settings(self) -> None:
        record = {
            "previous": None,
            "set": "allow",
            "skipped": None,
            "restored": False,
            "restored_values": None,
            "error": None,
        }
        self._run["restore"]["restricted"] = record
        sdk = self._sdk_level()
        if sdk is not None and sdk < 33:
            record["skipped"] = "API %d has no restricted settings" % sdk
            self._write_run()
            return
        record["previous"] = self._read_restricted_settings()
        self._write_run()
        for args in (("--uid", PACKAGE, RESTRICTED_OP, "allow"),
                     (PACKAGE, RESTRICTED_OP, "allow")):
            done = self._shell("appops", "set", *args)
            if done.returncode != 0:
                raise DeviceError(
                    "could not allow restricted settings for the accessibility "
                    "service: %s" % _result_text(done))
        self._write_run()

    def _read_restricted_settings(self) -> dict[str, str]:
        def one(args: Sequence[str]) -> str:
            done = self._shell("appops", "get", *args)
            return _appop_mode(_result_text(done), done.returncode, RESTRICTED_OP)
        return {
            "package": one((PACKAGE, RESTRICTED_OP)),
            "uid": one(("--uid", PACKAGE, RESTRICTED_OP)),
        }

    def _restore_restricted_settings(self) -> None:
        record = self._run.get("restore", {}).get("restricted")
        if not record:
            return
        if record.get("skipped"):
            record["restored"] = True
            self._write_run()
            return
        failures = []
        for target, mode in (record.get("previous") or {}).items():
            wanted = mode if mode != "unknown" else "default"
            if target == "uid":
                done = self._shell("appops", "set", "--uid", PACKAGE,
                                   RESTRICTED_OP, wanted)
            else:
                done = self._shell("appops", "set", PACKAGE,
                                   RESTRICTED_OP, wanted)
            if done.returncode != 0:
                failures.append(_result_text(done))
        record["restored_values"] = self._read_restricted_settings()
        record["restored"] = not failures
        record["error"] = "; ".join(failures) if failures else None
        self._run["restore"]["restored"] = (
            record["restored"]
            and (self._run["restore"].get("appop") is None
                 or self._run["restore"]["appop"].get("restored", False))
            and (self._run["restore"].get("accessibility") is None
                 or self._run["restore"]["accessibility"].get("restored", False)))
        self._write_run()

    def _sdk_level(self) -> int | None:
        done = self._shell("getprop", "ro.build.version.sdk")
        text = (done.stdout or "").strip()
        return int(text) if text.isdigit() else None

    def _setting(self, name: str) -> str:
        done = self._shell("settings", "get", "secure", name)
        text = (done.stdout or "").strip()
        return text if text else "null"

    def _enable_accessibility(self) -> None:
        # Android 13+ silently drops the service write when a sideloaded app is
        # still under restricted settings. Grant the app-op first; the write is
        # verified below so a device that ignores it says why, not "ui=off"
        # after twenty seconds.
        self._enable_restricted_settings()
        previous = {
            "enabled_accessibility_services": self._setting(
                "enabled_accessibility_services"),
            "accessibility_enabled": self._setting("accessibility_enabled"),
        }
        self._run["restore"]["accessibility"] = {
            "previous": previous,
            "changed": False,
            "restored": False,
            "error": None,
        }
        self._write_run()
        services = previous["enabled_accessibility_services"]
        if services in ("null", ""):
            wanted = SERVICE
        else:
            parts = services.split(":")
            wanted = services if SERVICE in parts else services + ":" + SERVICE
        if wanted != services:
            self._setting_put("enabled_accessibility_services", wanted)
            self._run["restore"]["accessibility"]["changed"] = True
        if previous["accessibility_enabled"] != "1":
            self._setting_put("accessibility_enabled", "1")
            self._run["restore"]["accessibility"]["changed"] = True
        self._write_run()
        services = self._setting("enabled_accessibility_services")
        enabled = self._setting("accessibility_enabled")
        if SERVICE not in services.split(":") or enabled != "1":
            raise DeviceError(
                "the system did not keep the accessibility settings "
                "(enabled_accessibility_services=%r, accessibility_enabled=%r); "
                "on Android 13+ a sideloaded app needs %s=allow"
                % (services, enabled, RESTRICTED_OP))
        self._wait_ui()

    def _setting_put(self, name: str, value: str) -> None:
        done = self._shell("settings", "put", "secure", name, value)
        if done.returncode != 0:
            raise DeviceError("could not set %s: %s"
                              % (name, _result_text(done)))

    def _restore_accessibility(self) -> None:
        record = self._run.get("restore", {}).get("accessibility")
        if not record:
            return
        failures = []
        for name, value in (record.get("previous") or {}).items():
            if value in ("null", ""):
                done = self._shell("settings", "delete", "secure", name)
            else:
                done = self._shell("settings", "put", "secure", name, value)
            if done.returncode != 0:
                failures.append(_result_text(done))
        record["restored"] = not failures
        record["error"] = "; ".join(failures) if failures else None
        appop = self._run["restore"].get("appop")
        self._run["restore"]["restored"] = (
            record["restored"] and (appop is None or appop.get("restored", False)))
        self._write_run()

    def _wait_ui(self) -> None:
        deadline = time.monotonic() + self.timeout
        last = ""
        while time.monotonic() <= deadline:
            reply = self._call("ui_status")
            fields = reply.fields
            if fields.get("ui") == "on":
                return
            last = reply.data.strip()
            time.sleep(self.poll)
        raise DeviceError(
            "accessibility did not bind within %.1f s (ui_status: %s)"
            % (self.timeout, last or "no answer"))

    def _start_capture(self) -> None:
        done = self._shell(
            "am", "start", "-n", ACTIVITY,
            "--ei", "port", "0", "--ei", "encoded_port", "0",
            "--ei", "scale", str(self.scale))
        if done.returncode != 0:
            raise DeviceError("am start failed: %s" % _result_text(done))
        self._wait_streaming()

    def _wait_streaming(self) -> None:
        deadline = time.monotonic() + self.timeout
        last: Reply | None = None
        while time.monotonic() <= deadline:
            last = self._call("status")
            fields = last.fields
            state = fields.get("state", "")
            if state == "streaming":
                return
            if state == "waiting_for_grant":
                raise DeviceError(
                    "screenstream is waiting for the projection grant: %s %s"
                    % (fields.get("reason", ""), fields.get("command", "")))
            if state == "failed":
                raise DeviceError(
                    "screenstream failed to start: %s"
                    % (fields.get("why") or fields.get("error")
                       or last.data.strip()))
            time.sleep(self.poll)
        detail = "" if last is None else last.data.strip()
        raise DeviceError("screenstream did not stream within %.1f s: %s"
                          % (self.timeout, detail or "no answer"))

    def _wait_recording_base(self) -> int:
        deadline = time.monotonic() + self.timeout
        last = ""
        while time.monotonic() <= deadline:
            reply = self._call("status")
            last = reply.data.strip()
            base = _int_or_none(reply.fields.get("recording_from_ns"))
            if base is not None and base > 0:
                return base
            time.sleep(self.poll)
        raise DeviceError(
            "the recording has no recording_from_ns within %.1f s: %s"
            % (self.timeout, last or "no answer"))

    def _start_ui_record(self) -> None:
        reply = self._require(
            self._call("ui_record",
                       "--extra", "format:s:json",
                       "--extra", "truncate:b:true"),
            "ui_record")
        path = reply.fields.get("record_path", "")
        self._remote_ui = path if path not in ("", "-") else None
        self._ui_record_started = True
        self._write_run()

    # -- stop steps --------------------------------------------------------

    def _stop_ui_record(self) -> None:
        try:
            reply = self._call("ui_record", "--extra", "off:b:true")
            if reply.code != 0:
                self._note_error("ui_record off: %s"
                                 % (reply.fields.get("why") or reply.data.strip()))
        except DeviceError as failed:
            self._note_error("ui_record off: %s" % failed)
        remote = self._remote_ui
        if not remote:
            remote = self._default_ui_dir()
        if remote:
            try:
                self._pull_dir(remote, self.out)
                self._record_ui_artifacts()
            except DeviceError as failed:
                self._note_error("the UI directory did not pull: %s" % failed)

    def _record_ui_artifacts(self) -> None:
        ui = {}
        for key, name in (("index", "index.csv"),
                          ("events", "events.ndjson"),
                          ("actions", "actions.jsonl")):
            if (self.out / name).is_file():
                ui[key] = name
        self._run["artifacts"]["ui"] = ui
        self._write_run()

    def _default_ui_dir(self) -> str:
        return "/sdcard/Android/data/%s/files/ui" % PACKAGE

    def _finalise_recording(self) -> None:
        remote = self._remote_recording
        base = self._recording_from_ns
        recorded_ms = self._recorded_ms
        try:
            reply = self._call("recording")
            if reply.code == 0:
                remote = reply.fields.get("recording_file") or remote
                final_base = _int_or_none(reply.fields.get("recording_from_ns"))
                if final_base is not None and final_base > 0:
                    base = final_base
                found_ms = _int_or_none(reply.fields.get("recorded_ms"))
                if found_ms is not None:
                    recorded_ms = found_ms
            else:
                self._note_error(
                    "recording: %s" % (reply.fields.get("why")
                                       or reply.fields.get("error")
                                       or reply.data.strip()))
                try:
                    status = self._call("status")
                    remote = status.fields.get("recording") or remote
                except DeviceError:
                    pass
        except DeviceError as failed:
            self._note_error("recording: %s" % failed)

        if base is not None and base > 0:
            self._recording_from_ns = base
            self._run["recording_from_ns"] = base
            self._recompute_marks()
        if recorded_ms is not None:
            self._run["duration_ms"] = recorded_ms

        if remote in (None, "", "-"):
            self._note_error("the recording reply did not name a file")
            self._write_run()
            return
        mp4 = self.out / "screen.mp4"
        try:
            self._pull(remote, mp4)
            self._run["artifacts"]["mp4"] = mp4.name
        except DeviceError as failed:
            self._note_error(str(failed))
            self._write_run()
            return

        sidecar = str(Path(remote).with_suffix(".frames.csv"))
        local_sidecar = self.out / "screen.frames.csv"
        try:
            self._pull(sidecar, local_sidecar)
            self._timeline = read_timeline(local_sidecar)
            self._run["artifacts"]["timeline"] = local_sidecar.name
            if (self._timeline.recording_from_ns is not None
                    and base is not None
                    and self._timeline.recording_from_ns != base):
                self._note_error(
                    "the frame sidecar says recording_from_ns=%d, the "
                    "recording reply says %d"
                    % (self._timeline.recording_from_ns, base))
        except (DeviceError, ValueError) as failed:
            self._run["artifacts"]["timeline"] = None
            self._note_error("the frame sidecar did not arrive: %s" % failed)
        if self._run.get("duration_ms") is None:
            self._run["duration_ms"] = _probe_duration_ms(mp4)
        self._write_run()

    def _recompute_marks(self) -> None:
        base = self._recording_from_ns
        if base is None:
            return
        for record in self._marks:
            offset = int(record["device_ns"]) - base
            record["offset_ns"] = offset
            record["offset_ms"] = offset / 1e6
        self._run["marks"] = [dict(item) for item in self._marks]

    def _stop_capture(self) -> None:
        try:
            reply = self._call("stop")
            if reply.code != 0:
                self._note_error("stop: %s"
                                 % (reply.fields.get("why") or reply.data.strip()))
        except DeviceError as failed:
            self._note_error("stop: %s" % failed)

    def _uninstall(self) -> None:
        if not self._installed_by_us:
            return
        try:
            done = self._exec("uninstall", PACKAGE)
            if done.returncode != 0:
                self._note_error("uninstall: %s" % _result_text(done))
            else:
                self._run["restore"]["uninstalled"] = True
        except DeviceError as failed:
            self._note_error(str(failed))

    # -- shared ------------------------------------------------------------

    def _gesture(self, method: str, instruction: str,
                 extras: Sequence[str]) -> Action:
        reply = self._call(method, *extras)
        fields = reply.fields
        result = _int_or_none(fields.get("result"))
        action = Action(
            method=method,
            instruction=fields.get("instruction") or instruction,
            result=result,
            state=fields.get("state", ""),
            device_ns=_int_or_none(fields.get("device_ns")),
            revision=_int_or_none(fields.get("revision")),
            steps=_int_or_none(fields.get("steps")),
            step=_int_or_none(fields.get("step")),
            why=fields.get("why", ""),
            at=_now(),
            fields=dict(fields),
        )
        self._gestures.append({
            "method": action.method,
            "instruction": action.instruction,
            "result": action.result,
            "state": action.state,
            "device_ns": action.device_ns,
            "revision": action.revision,
            "steps": action.steps,
            "step": action.step,
            "why": action.why,
            "at": action.at,
        })
        self._run["gestures"] = [dict(item) for item in self._gestures]
        self._write_run()
        if reply.code != 0 or result not in (None, 0):
            why = action.why or reply.data.strip() or "code %d" % reply.code
            raise GestureError("%s: %s" % (method, why), action)
        return action

    def _note_error(self, message: str) -> None:
        if message and message not in self._errors:
            self._errors.append(message)

    def _write_run(self) -> None:
        if not self._run:
            return
        self.out.mkdir(parents=True, exist_ok=True)
        self._run["errors"] = list(self._errors)
        payload = json.dumps(self._run, indent=2, ensure_ascii=False,
                             sort_keys=False) + "\n"
        target = self.out / "run.json"
        temporary = self.out / "run.json.tmp"
        temporary.write_text(payload, encoding="utf-8")
        os.replace(temporary, target)


def _version_name(text: str) -> str:
    match = re.search(r"versionName=(\S+)", text or "")
    return match.group(1) if match else ""


def _node_by_text(xml: str, label: str) -> ET.Element | None:
    """The first node whose text or content description is ``label``."""
    try:
        root = ET.fromstring(xml or "")
    except ET.ParseError:
        return None
    wanted = label.replace("\u2019", "'")
    for node in root.iter("node"):
        for key in ("text", "content-desc"):
            value = (node.attrib.get(key) or "").strip()
            if value.replace("\u2019", "'") == wanted:
                return node
    return None


def _node_centre(node: ET.Element) -> tuple[int, int] | None:
    """The node's own truncated centre, or ``None`` for malformed bounds."""
    match = _BOUNDS.match((node.attrib.get("bounds") or "").strip())
    if match is None:
        return None
    x1, y1, x2, y2 = (int(value) for value in match.groups())
    if x2 <= x1 or y2 <= y1:
        return None
    return (x1 + x2) // 2, (y1 + y2) // 2


def _dump_text(xml: str) -> str:
    """The first few text labels in a hierarchy, for an install failure."""
    try:
        root = ET.fromstring(xml or "")
    except ET.ParseError:
        return ""
    labels: list[str] = []
    for node in root.iter("node"):
        for key in ("text", "content-desc"):
            value = (node.attrib.get(key) or "").strip()
            if value and value not in labels:
                labels.append(value)
        if len(labels) >= 8:
            break
    return " | ".join(labels)[:500]


def _focused_window(dumpsys: str) -> str:
    """The focus line from ``dumpsys window``, or ``""`` when it has none."""
    for line in (dumpsys or "").splitlines():
        stripped = line.strip()
        for marker in ("mCurrentFocus=", "mFocusedWindow=", "mFocusedApp="):
            index = stripped.find(marker)
            if index < 0:
                continue
            value = stripped[index:]
            if value.endswith("null"):
                continue
            return value[:300]
    return ""


def _appop_mode(text: str, code: int, op: str = "PROJECT_MEDIA") -> str:
    if code != 0:
        return "unknown"
    match = re.search(r"%s:\s*([A-Za-z_]+)" % re.escape(op), text or "")
    if match:
        return match.group(1).lower()
    if "No operations" in (text or ""):
        return "default"
    return "unknown"


def _token(value: str) -> str:
    text = str(value)
    if ";" in text:
        raise ValueError("a selector value cannot contain ';'")
    if not text or '"' in text:
        raise ValueError("a selector value cannot be empty or contain '\"'")
    if any(character.isspace() for character in text):
        # The capture grammar has its own double-quote layer. This one is
        # inside the shell token; `Run._shell` then quotes the whole token for
        # adb, so the two layers survive independently.
        return '"' + text + '"'
    # A single quote is deliberately allowed: shlex.join round-trips it for
    # the adb/device-shell layer, and the capture grammar gives it no special
    # meaning. A double quote is refused because that grammar has no escape
    # for it, and `;` because it separates instructions.
    return text


def _mark_name(mark: Any) -> str:
    if isinstance(mark, Mark):
        return mark.name
    if isinstance(mark, Mapping):
        return str(mark.get("name", "frame"))
    if isinstance(mark, str):
        return mark
    return "frame"


def _safe(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("._")
    return cleaned or "frame"


def _probe_duration_ms(mp4: Path) -> int | None:
    ffprobe = os.environ.get("SCREENSTREAM_FFPROBE")
    if not ffprobe:
        ffmpeg = os.environ.get("SCREENSTREAM_FFMPEG")
        if ffmpeg:
            candidate = Path(ffmpeg).with_name("ffprobe")
            ffprobe = str(candidate) if candidate.is_file() else None
    if not ffprobe:
        ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        done = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(mp4)],
            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    try:
        return int(round(float(done.stdout.strip().splitlines()[0]) * 1000))
    except (ValueError, IndexError):
        return None
