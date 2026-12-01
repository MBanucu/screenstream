#!/usr/bin/env python3
"""A fake ``adb`` for the host-side run-helper tests.

Not a device and not an MP4: it answers the handful of commands
:class:`screenstream_client.run.Run` sends, keeps their state in
``$FAKE_ADB_STATE/state.json`` and logs every argv to ``calls.log``. A test
starts from ``FAKE_ADB_INIT`` (JSON merged over the defaults), points Run's
``adb=`` at ``[sys.executable, fakeadb.py]`` and then reads the run directory.

The remote filesystem is ``$FAKE_ADB_STATE/remote``; ``adb pull`` copies from
there. ``FAKE_ADB_MP4`` makes a pull of the recording copy a real fixture file
instead of the placeholder bytes, so a frame-extraction test can use ffmpeg
without this script pretending to encode anything.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import sys
import time
from pathlib import Path

PACKAGE = "io.github.mbanucu.screenstream.app"
BASE_NS = 1_000_000_000_000


def appop_key(op: str, uid: bool) -> str | None:
    """The state key for one app-op, or None when this fake does not model it."""
    if op == "PROJECT_MEDIA":
        return "appop_uid" if uid else "appop_package"
    if op == "ACCESS_RESTRICTED_SETTINGS":
        return "restricted_uid" if uid else "restricted_package"
    return None

DEFAULTS = {
    "installed": False,
    "version": "0.4.0",
    "install_version": None,
    "appop_package": "default",
    "appop_uid": "default",
    "restricted_package": "default",
    "restricted_uid": "default",
    "sdk": "35",
    "accessibility_services": None,
    "accessibility_enabled": None,
    "verifier": None,
    "install_block": False,
    "install_attempts": 0,
    "install_fail": False,
    "dialog_dismissed": False,
    "last_tap": None,
    "window": (
        "mCurrentFocus=Window{abc u0 "
        "com.example.launcher/com.example.launcher.MainActivity}\n"
        "mFocusedApp=ActivityRecord{def u0 "
        "com.example.launcher/.MainActivity}\n"
    ),
    "ui_dump": None,
    "ui_dump_file": None,
    "streaming": False,
    "recording": False,
    "finalised": False,
    "remote_recording": None,
    "recording_from_ns": BASE_NS,
    "recorded_ms": 0,
    "ui_on": False,
    "ui_record": False,
    "ui_path": "/sdcard/Android/data/%s/files/ui" % PACKAGE,
    "clock": BASE_NS,
    "revision": 1,
    "fail_recording": False,
}


def state_dir() -> Path:
    return Path(os.environ["FAKE_ADB_STATE"])


def load() -> dict:
    path = state_dir() / "state.json"
    state = dict(DEFAULTS)
    initial = os.environ.get("FAKE_ADB_INIT")
    if path.is_file():
        state.update(json.loads(path.read_text(encoding="utf-8")))
    elif initial:
        # The test's starting state, applied once: later commands mutate and
        # save the file, and a re-merge would undo them.
        state.update(json.loads(initial))
    return state


def save(state: dict) -> None:
    state_dir().mkdir(parents=True, exist_ok=True)
    (state_dir() / "state.json").write_text(
        json.dumps(state, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def remote(path: str) -> Path:
    clean = path.rstrip("/")
    if clean.endswith("/."):
        clean = clean[:-2]
    if clean.startswith("/sdcard/"):
        clean = clean[len("/sdcard/"):]
    else:
        clean = clean.lstrip("/")
    return state_dir() / "remote" / clean


def fields(**values) -> str:
    return "\n".join("%s=%s" % (key, value) for key, value in values.items())


def reply(code: int, data: str) -> None:
    print("Result: Bundle[{code=%d, data=%s}]" % (code, data))


def extras(args: list[str]) -> dict[str, str]:
    found: dict[str, str] = {}
    index = 0
    while index < len(args):
        if args[index] == "--extra" and index + 1 < len(args):
            name, _, rest = args[index + 1].partition(":")
            _, _, value = rest.partition(":")
            found[name] = value
            index += 1
        elif args[index] == "--arg" and index + 1 < len(args):
            # The provider's positional arg, which carries colons that some
            # Android `content` builds reject inside an --extra binding.
            found["arg"] = args[index + 1]
            index += 1
        index += 1
    return found


def status_body(state: dict) -> str:
    return fields(
        state="streaming" if state["streaming"] else "stopped",
        recording=state["remote_recording"] or "-",
        recorded_frames=2 if state["recording_from_ns"] else 0,
        recorded_ms=state["recorded_ms"],
        recording_from_ns=(
            state["recording_from_ns"] if state["recording_from_ns"] else "-"),
        recording_from_ns_state=(
            "known" if state["recording_from_ns"] else "unknown"),
        grant="yes",
    )


def ui_status_body(state: dict) -> str:
    return fields(
        ui="on" if state["ui_on"] else "off",
        revision=state["revision"],
        record="on" if state["ui_record"] else "off",
        record_path=state["ui_path"] if state["ui_record"] else "-",
    )


def write_ui_dir(state: dict, truncate: bool) -> None:
    directory = remote(state["ui_path"])
    if truncate and directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True, exist_ok=True)
    if not (directory / "index.csv").exists():
        (directory / "index.csv").write_text(
            "n,device_ns,wall_ms,revision,trigger,bytes,format\n"
            "1,%d,0,%d,start,2,json\n" % (BASE_NS, state["revision"]),
            encoding="utf-8")
        (directory / "events.ndjson").write_text("", encoding="utf-8")
        (directory / "ui-00001.json").write_text(
            json.dumps({"v": 1, "device_ns": BASE_NS, "revision": 1,
                        "root": {"text": "Hello"}}) + "\n",
            encoding="utf-8")
        (directory / "latest.json").write_text(
            (directory / "ui-00001.json").read_text(encoding="utf-8"),
            encoding="utf-8")
        (directory / "actions.jsonl").write_text("", encoding="utf-8")


def content_call(state: dict, args: list[str]) -> None:
    method = ""
    for index, token in enumerate(args):
        if token == "--method" and index + 1 < len(args):
            method = args[index + 1]
    given = extras(args)
    if method == "status":
        reply(0, status_body(state))
        return
    if method == "start":
        state["streaming"] = True
        reply(0, status_body(state))
        return
    if method == "record":
        if not state["streaming"]:
            reply(400, "state=stopped\nerror=nothing is streaming")
            return
        state["recording"] = True
        state["recording_from_ns"] = BASE_NS
        state["remote_recording"] = (
            "/sdcard/Android/data/%s/files/recordings/screen-1.mp4" % PACKAGE)
        save(state)
        reply(0, status_body(state))
        return
    if method == "recording":
        if not state["recording"]:
            reply(400, "state=stopped\nerror=not recording")
            return
        if state["fail_recording"]:
            reply(400, "error=the recording did not finish")
            return
        state["recording"] = False
        state["finalised"] = True
        state["recorded_ms"] = 2000
        source = remote(state["remote_recording"])
        source.parent.mkdir(parents=True, exist_ok=True)
        fixture = os.environ.get("FAKE_ADB_MP4")
        if fixture:
            shutil.copyfile(fixture, source)
        else:
            source.write_bytes(b"not-an-mp4-this-test-does-not-encode")
        sidecar = source.with_suffix(".frames.csv")
        sidecar.write_text(
            "# screenstream frame timeline\n"
            "# recording_from_ns=%d\n"
            "# timescale=90000\n"
            "number,pts_ms,device_ns\n"
            "0,0,%d\n"
            "1,500,%d\n"
            "2,1000,%d\n"
            % (BASE_NS, BASE_NS, BASE_NS + 500_000_000,
               BASE_NS + 1_000_000_000),
            encoding="utf-8")
        save(state)
        reply(0, status_body(state) + "\nrecording_file="
              + state["remote_recording"])
        return
    if method == "stop":
        state["streaming"] = False
        state["recording"] = False
        save(state)
        reply(0, "state=stopped")
        return
    if method == "ui_status":
        reply(0, ui_status_body(state))
        return
    if method == "ui_record":
        if given.get("off") == "true":
            state["ui_record"] = False
            save(state)
            reply(0, "state=ok\n" + ui_status_body(state))
            return
        if not state["ui_on"]:
            reply(400, "state=failed\nwhy=accessibility off")
            return
        state["ui_record"] = True
        write_ui_dir(state, given.get("truncate") == "true")
        save(state)
        reply(0, "state=ok\n" + ui_status_body(state))
        return
    if method == "ui_marker":
        if not state["ui_record"]:
            reply(400, "state=failed\nwhy=not recording")
            return
        state["clock"] += 1_000_000_000
        state["revision"] += 1
        save(state)
        reply(0, fields(state="ok", device_ns=state["clock"],
                         revision=state["revision"], n=2))
        return
    if method == "ui_sequence":
        script = given.get("script") or given.get("arg", "")
        steps = len([part for part in script.split(";") if part.strip()])
        if "REFUSE" in script:
            reply(400, fields(result=2, state="refused",
                              why="no instruction called REFUSE",
                              steps=steps, step=1,
                              device_ns=0, revision=0))
            return
        if "FAIL" in script:
            reply(0, fields(result=1, state="failed", step=1, steps=steps,
                            instruction=script, why="node not found",
                            device_ns=state["clock"],
                            revision=state["revision"]))
            return
        if steps == 0:
            reply(400, fields(result=2, state="refused",
                              why="the script is empty", steps=0, step=0,
                              device_ns=0, revision=0))
            return
        state["clock"] += 5_000_000
        action = {"start_ns": state["clock"],
                  "end_ns": state["clock"] + 5_000_000,
                  "kind": "sequence", "detail": script}
        directory = remote(state["ui_path"])
        if directory.is_dir():
            with (directory / "actions.jsonl").open("a", encoding="utf-8") as out:
                out.write(json.dumps(action) + "\n")
        save(state)
        reply(0, fields(result=0, state="ok", step=steps, steps=steps,
                         instruction=script, device_ns=state["clock"],
                         revision=state["revision"]))
        return
    if method in ("ui_tap", "ui_swipe"):
        state["clock"] += 5_000_000
        save(state)
        reply(0, fields(result=0, state="ok", device_ns=state["clock"],
                         revision=state["revision"]))
        return
    if method == "ui":
        to = given.get("to", "snapshots/snapshot.json")
        device_path = "/sdcard/Android/data/%s/files/%s" % (PACKAGE, to)
        target = remote(device_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps({"v": 1, "device_ns": state["clock"],
                        "revision": state["revision"],
                        "root": {"text": "Hello"}}) + "\n",
            encoding="utf-8")
        state["clock"] += 1_000_000
        save(state)
        reply(0, fields(state="ok", format=given.get("format", "json"),
                         device_ns=state["clock"], revision=state["revision"],
                         bytes=target.stat().st_size,
                         path=device_path))
        return
    reply(400, "error=unknown method %s" % method)


def _lexer(command: str):
    lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return lexer


def split_commands(command: str) -> list[list[str]]:
    """Tokenise one ``adb shell`` command string the way the device does.

    ``adb`` joins its argv after ``shell`` with spaces and hands the result to
    the device's ``sh -c``. The shell tokenises that string, so a space inside
    an unquoted word is a boundary, and an unquoted ``;`` separates commands.
    ``punctuation_chars`` makes shlex emit ``;`` as its own token; quoted
    semicolons stay inside their word. This is the model that would have caught
    the bug: the old code passed each argv element straight through, so the
    fake never noticed the phone re-splitting it.
    """
    tokens = list(_lexer(command))
    commands: list[list[str]] = []
    current: list[str] = []
    for token in tokens:
        if token == ";":
            if current:
                commands.append(current)
            current = []
        else:
            current.append(token)
    if current:
        commands.append(current)
    return commands


def run_shell(state: dict, command: str) -> int:
    """Run every ``;``-separated command and return the last status."""
    status = 0
    for tokens in split_commands(command):
        status = shell(state, tokens)
    return status


def shell(state: dict, args: list[str]) -> int:
    if not args:
        return 1
    if args[0] == "content":
        content_call(state, args)
        return 0
    if args[:2] == ["getprop", "ro.build.version.sdk"]:
        print(state["sdk"])
        return 0
    if args[:2] == ["pm", "path"]:
        if state["installed"]:
            print("package:/data/app/%s/base.apk" % PACKAGE)
            return 0
        return 1
    if args[:2] == ["dumpsys", "package"]:
        if not state["installed"]:
            print("Unable to find package: %s" % PACKAGE)
            return 1
        print("Packages:")
        print("  Package [%s] (abc):" % PACKAGE)
        print("    versionName=%s" % state["version"])
        return 0
    if args[:2] == ["appops", "get"]:
        uid = "--uid" in args
        op = args[-1]
        key = appop_key(op, uid)
        if key is None:
            return 1
        mode = state[key]
        if mode == "default":
            print("No operations.")
        else:
            print("%s: %s; time=+1s ago" % (op, mode))
        return 0
    if args[:2] == ["appops", "set"]:
        uid = "--uid" in args
        op, mode = args[-2], args[-1]
        key = appop_key(op, uid)
        if key is None:
            return 1
        state[key] = mode
        save(state)
        return 0
    if args[:2] == ["dumpsys", "window"]:
        print(state["window"], end="")
        return 0
    if args[:2] == ["uiautomator", "dump"]:
        if len(args) < 3:
            print("ERROR: no dump path", file=sys.stderr)
            return 1
        if state["ui_dump_file"]:
            path = Path(state["ui_dump_file"])
            if not path.is_file():
                print("ERROR: no fixture at %s" % path, file=sys.stderr)
                return 1
            xml = path.read_text(encoding="utf-8")
        elif state["ui_dump"]:
            xml = state["ui_dump"]
        else:
            xml = "<hierarchy rotation=\"0\"></hierarchy>\n"
        target = remote(args[2])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(xml, encoding="utf-8")
        print("UI hierchary dumped to: %s" % args[2])
        return 0
    if args[:2] == ["input", "tap"]:
        if len(args) < 4:
            return 1
        x, y = int(args[2]), int(args[3])
        state["last_tap"] = [x, y]
        if state["install_block"]:
            state["install_block"] = False
            state["dialog_dismissed"] = True
        save(state)
        return 0
    if args[:1] == ["rm"]:
        target = remote(args[-1])
        if target.is_file():
            target.unlink()
        return 0
    if args[:3] == ["settings", "get", "global"]:
        if args[3] != "verifier_verify_adb_installs":
            return 1
        value = state["verifier"]
        print("null" if value is None else value)
        return 0
    if args[:3] == ["settings", "put", "global"]:
        if args[3] != "verifier_verify_adb_installs":
            return 1
        state["verifier"] = args[4]
        save(state)
        return 0
    if args[:3] == ["settings", "delete", "global"]:
        if args[3] != "verifier_verify_adb_installs":
            return 1
        state["verifier"] = None
        save(state)
        return 0
    if args[:3] == ["settings", "get", "secure"]:
        key = args[3]
        if key == "enabled_accessibility_services":
            value = state["accessibility_services"]
        else:
            value = state["accessibility_enabled"]
        print("null" if value is None else value)
        return 0
    if args[:3] == ["settings", "put", "secure"]:
        # Android 13+ accepts the command and silently drops the write while a
        # sideloaded app is restricted. The client must grant the app-op first;
        # modelling the drop is what makes that grant part of the tested path.
        if int(state["sdk"]) >= 33 and state["restricted_package"] != "allow":
            return 0
        key, value = args[3], args[4]
        if key == "enabled_accessibility_services":
            state["accessibility_services"] = value
        else:
            state["accessibility_enabled"] = value
            state["ui_on"] = value == "1"
        save(state)
        return 0
    if args[:3] == ["settings", "delete", "secure"]:
        key = args[3]
        if key == "enabled_accessibility_services":
            state["accessibility_services"] = None
        else:
            state["accessibility_enabled"] = None
        save(state)
        return 0
    if args[:2] == ["am", "start"]:
        state["streaming"] = True
        save(state)
        print("Starting: Intent { ... }")
        return 0
    return 1


def main(argv: list[str]) -> int:
    state = load()
    calls = state_dir() / "calls.log"
    state_dir().mkdir(parents=True, exist_ok=True)
    with calls.open("a", encoding="utf-8") as log:
        log.write(" ".join(argv) + "\n")
    args = list(argv)
    if args[:1] == ["-s"]:
        args = args[2:]
    if not args:
        return 2
    if args[0] == "shell":
        # adb itself joins the post-`shell` argv with spaces; model that here
        # rather than trusting the caller's split.
        return run_shell(state, " ".join(args[1:]))
    if args[0] == "install":
        state["install_attempts"] += 1
        save(state)
        if state["install_block"]:
            # The dialog is up and adb waits for an answer the host cannot
            # give; Run's exec timeout kills this process.
            time.sleep(60)
        if state["install_fail"]:
            print("Failure [INSTALL_FAILED_INVALID_APK]")
            return 1
        state["installed"] = True
        if state["install_version"]:
            # The file this fake installs reports the version the test names.
            state["version"] = state["install_version"]
        save(state)
        print("Success")
        return 0
    if args[0] == "uninstall":
        state["installed"] = False
        state["streaming"] = False
        save(state)
        print("Success")
        return 0
    if args[0] == "pull":
        source = remote(args[1])
        destination = Path(args[2])
        if source.is_dir():
            destination.mkdir(parents=True, exist_ok=True)
            for item in source.iterdir():
                shutil.copy2(item, destination / item.name)
        elif source.is_file():
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)
        else:
            print("adb: error: remote object '%s' does not exist" % args[1],
                  file=sys.stderr)
            return 1
        print("1 file pulled")
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
