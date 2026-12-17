#!/usr/bin/env python3
"""Shared wire contract for the EasySMX X15 digital controller.

Unix stream socket ``/tmp/easysmx-x15-sim.sock``: one JSON object, one
newline, one JSON object back. UDP telemetry arrives on 127.0.0.1:45822.
Stdlib only. Other panes own the simulator; this module is the client.
"""

from __future__ import annotations

import json
import os
import socket
from pathlib import Path

SOCK_PATH = "/tmp/easysmx-x15-sim.sock"
UDP_HOST = "127.0.0.1"
UDP_PORT = 45822

REPO_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = REPO_ROOT / "scenarios"

BUTTONS = (
    "a",
    "b",
    "x",
    "y",
    "lb",
    "rb",
    "back",
    "start",
    "guide",
    "l3",
    "r3",
    "dpad_up",
    "dpad_down",
    "dpad_left",
    "dpad_right",
    "m1",
    "m2",
)
AXES = ("lx", "ly", "rx", "ry", "lt", "rt")
STICKS = ("lx", "ly", "rx", "ry")
TRIGGERS = ("lt", "rt")
MODES = ("dongle_24g", "bluetooth", "usb_c")
LAYOUTS = ("pc_xinput", "switch")
FAULTS = ("usbc_rumble_loop", "disconnect", "none")
COMMANDS = ("set", "press", "mode", "layout", "fault", "remap", "reset", "state")

# Scenario files this pane owns. --validate-all requires every one of them.
REQUIRED_SCENARIOS = (
    "dj_mix_full.json",
    "hotcue_clear_and_juggle.json",
    "deck_reset_chord.json",
    "m1_m2_paddles.json",
    "usbc_fault_recovery.json",
    "stress_1000hz_fuzz.json",
)

SCHEMA = "easysmx-x15-scenario/1"
MAX_DELAY_MS = 120_000
MAX_PRESS_MS = 5_000
MAX_STEPS = 5_000


class WireError(Exception):
    """Socket or reply failure."""


class ContractError(ValueError):
    """A command or scenario step breaks the wire contract."""


def default_state() -> dict:
    """Idle pad snapshot matching the UDP telemetry shape."""
    return {
        "model": "EasySMX-X15",
        "vid": "045e",
        "pid": "028e",
        "dongle": "1a34:f517",
        "mode": "dongle_24g",
        "layout": "pc_xinput",
        "connected": False,
        "hz": 1000,
        "seq": 0,
        "fault": "none",
        "rumble": {"left": 0, "right": 0},
        "turbo": {"button": "", "speed": 0},
        "rgb": {"mode": "solid", "color": "#22d3ee"},
        "buttons": {name: 0 for name in BUTTONS},
        "axes": {name: 0.0 for name in AXES},
        "remap": {"m1": "dpad_left", "m2": "dpad_right"},
        "uinput_active": False,
    }


def _is_bool(value) -> bool:
    return isinstance(value, bool)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _fail(message: str) -> None:
    raise ContractError(message)


def check_axis(name: str, value) -> float:
    if name not in AXES:
        _fail(f"unknown axis {name!r}")
    if not _is_number(value):
        _fail(f"axis {name} must be a number, got {value!r}")
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        _fail(f"axis {name} is not finite")
    if name in TRIGGERS:
        if number < -1e-9 or number > 1.0 + 1e-9:
            _fail(f"trigger {name} must be in [0, 1], got {number}")
    elif number < -1.0 - 1e-9 or number > 1.0 + 1e-9:
        _fail(f"stick {name} must be in [-1, 1], got {number}")
    return number


def check_button_value(name: str, value) -> int:
    if name not in BUTTONS:
        _fail(f"unknown button {name!r}")
    if _is_bool(value) or value not in (0, 1):
        _fail(f"button {name} must be 0 or 1, got {value!r}")
    return int(value)


def validate_payload(payload: dict) -> dict:
    """Validate a flattened wire object. Returns the same dict."""
    if not isinstance(payload, dict):
        _fail("payload must be an object")
    cmd = payload.get("cmd")
    if cmd not in COMMANDS:
        _fail(f"unknown cmd {cmd!r}")
    allowed = {
        "set": {"cmd", "buttons", "axes"},
        "press": {"cmd", "button", "ms"},
        "mode": {"cmd", "mode"},
        "layout": {"cmd", "layout"},
        "fault": {"cmd", "type"},
        "remap": {"cmd", "m1", "m2"},
        "reset": {"cmd"},
        "state": {"cmd"},
    }[cmd]
    extra = set(payload) - allowed
    if extra:
        _fail(f"{cmd} has unexpected fields {sorted(extra)}")

    if cmd == "set":
        buttons = payload.get("buttons")
        axes = payload.get("axes")
        if buttons is None and axes is None:
            _fail("set needs buttons and/or axes")
        if buttons is not None:
            if not isinstance(buttons, dict) or not buttons:
                _fail("set.buttons must be a non-empty object")
            for name, value in buttons.items():
                check_button_value(name, value)
        if axes is not None:
            if not isinstance(axes, dict) or not axes:
                _fail("set.axes must be a non-empty object")
            for name, value in axes.items():
                check_axis(name, value)
    elif cmd == "press":
        check_button_value(payload.get("button", ""), 1)
        ms = payload.get("ms")
        if not _is_int(ms) or not (1 <= ms <= MAX_PRESS_MS):
            _fail(f"press.ms must be an int in 1..{MAX_PRESS_MS}")
    elif cmd == "mode":
        if payload.get("mode") not in MODES:
            _fail(f"mode must be one of {MODES}")
    elif cmd == "layout":
        if payload.get("layout") not in LAYOUTS:
            _fail(f"layout must be one of {LAYOUTS}")
    elif cmd == "fault":
        if payload.get("type") not in FAULTS:
            _fail(f"fault type must be one of {FAULTS}")
    elif cmd == "remap":
        check_button_value(payload.get("m1", ""), 1)
        check_button_value(payload.get("m2", ""), 1)
    return payload


def flatten_step(cmd: str, args: dict | None) -> dict:
    """Turn a scenario step's cmd + args into the on-wire object."""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        _fail("args must be an object")
    payload = {"cmd": cmd}
    payload.update(args)
    return validate_payload(payload)


def dumps_line(payload: dict) -> bytes:
    validate_payload(payload)
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    if "\n" in text:
        _fail("payload encoded with a newline")
    return text.encode("ascii") + b"\n"


class WireClient:
    """Persistent Unix-stream client. One command, one reply line."""

    def __init__(self, path: str = SOCK_PATH, timeout: float = 1.0):
        self.path = path
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._fp = None

    def close(self) -> None:
        fp, self._fp = self._fp, None
        sock, self._sock = self._sock, None
        if fp is not None:
            try:
                fp.close()
            except OSError:
                pass
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass

    def _connect(self) -> None:
        self.close()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        try:
            sock.connect(self.path)
        except OSError as exc:
            sock.close()
            raise WireError(
                f"cannot connect to {self.path} ({exc}). Is the X15 sim running?"
            ) from exc
        self._sock = sock
        self._fp = sock.makefile("rwb", buffering=0)

    def transact(self, payload: dict) -> dict:
        line = dumps_line(payload)
        last_error: Exception | None = None
        for attempt in (1, 2):
            try:
                if self._fp is None:
                    self._connect()
                assert self._sock is not None and self._fp is not None
                self._sock.settimeout(self.timeout)
                self._fp.write(line)
                reply = self._fp.readline()
                if not reply:
                    raise WireError("sim closed the socket before a reply")
                try:
                    parsed = json.loads(reply.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise WireError(f"reply is not JSON: {reply[:120]!r}") from exc
                if not isinstance(parsed, dict):
                    raise WireError("reply JSON must be an object")
                return parsed
            except (OSError, WireError) as exc:
                last_error = exc
                self.close()
                if attempt == 2:
                    break
        if isinstance(last_error, WireError):
            raise last_error
        raise WireError(str(last_error or "wire transaction failed"))

    def __enter__(self) -> WireClient:
        return self

    def __exit__(self, *_) -> None:
        self.close()


def _clip_unit(value, lo: float, hi: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return 0.0
    if number != number or number in (float("inf"), float("-inf")):
        return 0.0
    if number < lo:
        return lo
    if number > hi:
        return hi
    return number


def _as_int(value, default: int = 0) -> int:
    if _is_bool(value):
        return int(value)
    if _is_number(value):
        return int(value)
    return default


def merge_state(state: dict, message: dict) -> bool:
    """Merge a telemetry datagram or a command reply into ``state``.

    Returns True when the message carried pad fields. ``{"ok": true}`` and
    bare acknowledgements leave the snapshot alone. Nested ``state`` wins
    when the sim wraps a snapshot that way.
    """
    if not isinstance(message, dict):
        return False
    src = message["state"] if isinstance(message.get("state"), dict) else message
    keys = (
        "buttons",
        "axes",
        "mode",
        "layout",
        "fault",
        "hz",
        "connected",
        "uinput_active",
        "seq",
        "rumble",
        "rgb",
        "remap",
        "turbo",
        "model",
        "vid",
        "pid",
        "dongle",
    )
    if not any(key in src for key in keys):
        return False

    if isinstance(src.get("buttons"), dict):
        for name, value in src["buttons"].items():
            if name in state["buttons"] and not _is_bool(value) and value in (0, 1):
                state["buttons"][name] = int(value)
            elif name in state["buttons"] and _is_bool(value):
                state["buttons"][name] = int(value)
    if isinstance(src.get("axes"), dict):
        for name, value in src["axes"].items():
            if name in STICKS:
                state["axes"][name] = _clip_unit(value, -1.0, 1.0)
            elif name in TRIGGERS:
                state["axes"][name] = _clip_unit(value, 0.0, 1.0)
    if src.get("mode") in MODES:
        state["mode"] = src["mode"]
    if src.get("layout") in LAYOUTS:
        state["layout"] = src["layout"]
    if src.get("fault") in FAULTS:
        state["fault"] = src["fault"]
    if "hz" in src and _is_number(src["hz"]):
        state["hz"] = max(0, _as_int(src["hz"]))
    if "seq" in src and _is_number(src["seq"]):
        state["seq"] = max(0, _as_int(src["seq"]))
    if "connected" in src and isinstance(src["connected"], bool):
        state["connected"] = src["connected"]
    if "uinput_active" in src and isinstance(src["uinput_active"], bool):
        state["uinput_active"] = src["uinput_active"]
    if isinstance(src.get("rumble"), dict):
        for side in ("left", "right"):
            if side in src["rumble"] and _is_number(src["rumble"][side]):
                state["rumble"][side] = max(0.0, float(src["rumble"][side]))
    if isinstance(src.get("rgb"), dict):
        mode = src["rgb"].get("mode")
        color = src["rgb"].get("color")
        if isinstance(mode, str) and mode:
            state["rgb"]["mode"] = mode
        if isinstance(color, str) and color:
            state["rgb"]["color"] = color
    if isinstance(src.get("remap"), dict):
        for paddle in ("m1", "m2"):
            target = src["remap"].get(paddle)
            if isinstance(target, str) and target:
                state["remap"][paddle] = target
    if isinstance(src.get("turbo"), dict):
        button = src["turbo"].get("button", "")
        speed = src["turbo"].get("speed", 0)
        if isinstance(button, str):
            state["turbo"]["button"] = button
        if _is_number(speed):
            state["turbo"]["speed"] = max(0, _as_int(speed))
    for ident in ("model", "vid", "pid", "dongle"):
        if isinstance(src.get(ident), str) and src[ident]:
            state[ident] = src[ident]
    return True


def apply_local(state: dict, payload: dict) -> None:
    """Optimistic snapshot update so the diagram tracks a command at once."""
    cmd = payload.get("cmd")
    if cmd == "reset":
        fresh = default_state()
        state.clear()
        state.update(fresh)
        return
    if cmd == "set":
        merge_state(state, payload)
        return
    if cmd == "press":
        name = payload.get("button")
        if name in state["buttons"]:
            state["buttons"][name] = 1
        return
    if cmd == "mode":
        state["mode"] = payload["mode"]
        return
    if cmd == "layout":
        state["layout"] = payload["layout"]
        return
    if cmd == "fault":
        state["fault"] = payload["type"]
        return
    if cmd == "remap":
        state["remap"]["m1"] = payload["m1"]
        state["remap"]["m2"] = payload["m2"]


def validate_scenario(doc: dict, source: str = "<scenario>") -> dict:
    """Validate a scenario document. Returns it unchanged on success."""
    if not isinstance(doc, dict):
        _fail(f"{source}: document must be a JSON object")
    if doc.get("schema") != SCHEMA:
        _fail(f"{source}: schema must be {SCHEMA!r}")
    name = doc.get("name")
    if not isinstance(name, str) or not name.strip():
        _fail(f"{source}: name must be a non-empty string")
    description = doc.get("description")
    if not isinstance(description, str) or not description.strip():
        _fail(f"{source}: description must be a non-empty string")
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        _fail(f"{source}: steps must be a non-empty array")
    if len(steps) > MAX_STEPS:
        _fail(f"{source}: {len(steps)} steps exceeds {MAX_STEPS}")
    allowed = {"delay_ms", "cmd", "args", "expected_notes", "id"}
    for index, step in enumerate(steps):
        where = f"{source}: step {index}"
        if not isinstance(step, dict):
            _fail(f"{where} must be an object")
        extra = set(step) - allowed
        if extra:
            _fail(f"{where} has unexpected fields {sorted(extra)}")
        if "id" in step and (not isinstance(step["id"], str) or not step["id"].strip()):
            _fail(f"{where} id must be a non-empty string")
        delay = step.get("delay_ms")
        if not _is_int(delay) or not (0 <= delay <= MAX_DELAY_MS):
            _fail(f"{where} delay_ms must be an int in 0..{MAX_DELAY_MS}")
        cmd = step.get("cmd")
        if not isinstance(cmd, str):
            _fail(f"{where} cmd must be a string")
        notes = step.get("expected_notes")
        if not isinstance(notes, str) or not notes.strip():
            _fail(f"{where} expected_notes must be a non-empty string")
        args = step.get("args", {})
        try:
            flatten_step(cmd, args)
        except ContractError as exc:
            _fail(f"{where}: {exc}")
    return doc


def load_scenario(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"{path}: {exc}") from exc
    try:
        doc = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ContractError(f"{path}: invalid JSON ({exc})") from exc
    return validate_scenario(doc, str(path))


def scenario_paths(directory: Path | None = None) -> list[Path]:
    folder = directory or SCENARIOS_DIR
    if not folder.is_dir():
        _fail(f"scenarios directory missing: {folder}")
    found = sorted(folder.glob("*.json"))
    names = {path.name for path in found}
    missing = [name for name in REQUIRED_SCENARIOS if name not in names]
    if missing:
        _fail(f"{folder}: missing required scenarios {missing}")
    return found


def recv_udp(sock: socket.socket) -> dict | None:
    """Read one datagram. Returns None on timeout, raises WireError on garbage."""
    try:
        data, _addr = sock.recvfrom(65535)
    except socket.timeout:
        return None
    except OSError as exc:
        raise WireError(f"udp read failed: {exc}") from exc
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WireError(f"udp payload is not JSON: {data[:80]!r}") from exc
    if not isinstance(parsed, dict):
        raise WireError("udp JSON must be an object")
    return parsed


def bind_udp(host: str = UDP_HOST, port: int = UDP_PORT) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError as exc:
        sock.close()
        raise WireError(f"cannot bind udp {host}:{port} ({exc})") from exc
    return sock


def unlink_quiet(path: str) -> None:
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
