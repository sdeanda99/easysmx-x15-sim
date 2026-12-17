#!/usr/bin/env python3
"""Interactive curses diagram of the EasySMX X15, plus offline checks.

The picture is a pure function of a telemetry snapshot, so ``--self-check``
and ``--demo`` render it with no TTY and no simulator. Interactive mode
listens for UDP telemetry on 127.0.0.1:45822 and sends the wire commands
to /tmp/easysmx-x15-sim.sock.

Stick signs follow SDL, which the Spatial Console mapper also uses:
lx+ is right, ly+ is down. Triggers run from 0 at rest to 1 fully pulled.
"""

from __future__ import annotations

import argparse
import json
import queue
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import x15_wire as wire

GRID_COLS = 9
GRID_ROWS = 5
BAR_WIDTH = 10
PRESS_MS = 80

HELP_LINES = (
    "a b x y press face    A B X Y toggle    [ ] LB/RB press    { } toggle",
    "g - = guide/back/start press     G _ + toggle",
    ", . L3/R3 press        < > toggle        n m M1/M2 press   N M toggle",
    "arrows dpad press",
    "w s nudge LY up/down   f d nudge LX left/right    W S F D snap full",
    "i k nudge RY up/down   j l nudge RX left/right    I K J L snap full",
    "z v nudge LT/RT in     Z V toggle that trigger full / released",
    "space center sticks    \\ release every button    0 reset sim    9 state",
    "1 dongle_24g   2 bluetooth   3 usb_c   4 layout   5 fault   6 DJ remap",
    "7 remap M1->a M2->b     q quit     ? this help",
    "SDL: lx+ right, ly+ down. |stick| >= 0.60 steps the Spatial Console.",
    "Rear M1/M2 show their live remap targets under the pad.",
)


def _bar(value: float, width: int = BAR_WIDTH) -> str:
    """Hash bar. Values above 1 are treated as 0..255 rumble magnitudes."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        number = 0.0
    if number != number or number < 0 or number in (float("inf"), float("-inf")):
        number = 0.0
    if number > 1.0:
        fraction = min(number, 255.0) / 255.0
    else:
        fraction = number
    filled = int(round(fraction * width))
    if filled < 0:
        filled = 0
    if filled > width:
        filled = width
    return "#" * filled + "-" * (width - filled)


def _cell(value: float, slots: int) -> int:
    clamped = max(-1.0, min(1.0, float(value)))
    return int(round((clamped + 1.0) / 2.0 * (slots - 1)))


def stick_grid(x: float, y: float, cols: int = GRID_COLS, rows: int = GRID_ROWS) -> list[str]:
    """2D Hall grid. ``y`` is SDL-style, so positive y sits on the bottom row."""
    gx = _cell(x, cols)
    gy = _cell(y, rows)
    lines = []
    for row in range(rows):
        cells = []
        for col in range(cols):
            if col == gx and row == gy:
                cells.append("@")
            elif col == cols // 2 and row == rows // 2:
                cells.append("+")
            else:
                cells.append(".")
        lines.append(" ".join(cells))
    return lines


def _yn(flag: bool) -> str:
    return "yes" if flag else "no"


def _glyph(pressed: bool, label: str) -> str:
    return f"[{label}]" if pressed else f"({label})"


def _turbo_text(turbo: dict) -> str:
    button = str(turbo.get("button") or "")
    speed = turbo.get("speed") or 0
    if not button and not speed:
        return "off"
    if button and speed:
        return f"{button}@{speed}"
    return button or str(speed)


def render_lines(state: dict) -> list[str]:
    """Spatial pad diagram. Pressed controls use ``[LABEL]``, idle use ``(LABEL)``."""
    buttons = state["buttons"]
    axes = state["axes"]
    rgb = state["rgb"]
    remap = state["remap"]
    g = lambda name, label: _glyph(bool(buttons.get(name)), label)

    lines = [
        (
            f"{state['model']}  VID {state['vid']}  PID {state['pid']}"
            f"  DONGLE {state['dongle']}"
        ),
        (
            f"MODE {state['mode']}  LAYOUT {state['layout']}"
            f"  POLL {state['hz']} Hz  SEQ {state['seq']}"
        ),
        (
            f"RGB {rgb['mode']} {rgb['color']}  UINPUT {_yn(state['uinput_active'])}"
            f"  CONN {_yn(state['connected'])}  TURBO {_turbo_text(state['turbo'])}"
        ),
        (
            f"RUMBLE L {_bar(state['rumble']['left'])}  R {_bar(state['rumble']['right'])}"
            f"  FAULT {state['fault']}"
        ),
        f"LT Hall {_bar(axes['lt'])}           RT Hall {_bar(axes['rt'])}",
        f"{g('lb', 'LB'):<18}{g('rb', 'RB')}",
        "L Hall stick                 R Hall stick",
        (
            f"LX {axes['lx']:+.2f}  LY {axes['ly']:+.2f}"
            f"       RX {axes['rx']:+.2f}  RY {axes['ry']:+.2f}"
        ),
    ]
    left = stick_grid(axes["lx"], axes["ly"])
    right = stick_grid(axes["rx"], axes["ry"])
    for lrow, rrow in zip(left, right):
        lines.append(f"L| {lrow}   R| {rrow}")
    lines.append(f"{g('l3', 'L3'):<23}{g('r3', 'R3')}")
    lines.append(f"{'DPAD':^18}{'FACE':^13}")
    lines.append(
        f"{g('dpad_up', 'UP'):^18}{g('y', 'Y'):^13}"
    )
    lines.append(
        f"{(g('dpad_left', 'LEFT') + '  ' + g('dpad_right', 'RIGHT')):^18}"
        f"{(g('x', 'X') + '   ' + g('b', 'B')):^13}"
    )
    lines.append(f"{g('dpad_down', 'DOWN'):^18}{g('a', 'A'):^13}")
    lines.append(
        f"{g('back', 'BACK'):<12}{g('guide', 'GUIDE'):<12}{g('start', 'START')}"
    )
    lines.append("REAR PADDLES")
    lines.append(
        f"{g('m1', 'M1')}->{remap.get('m1', '?')}    "
        f"{g('m2', 'M2')}->{remap.get('m2', '?')}"
    )
    return lines


def render_pad(state: dict) -> str:
    return "\n".join(render_lines(state)) + "\n"


def marker_at(lines: list[str], prefix: str) -> tuple[int, int, int, int] | None:
    """Return (col, row, cols, rows) of ``@`` inside one stick grid.

    Left and right grids share a line (``L| ...   R| ...``), so the prefix is
    sought inside the line and only dot/plus/marker cells are kept.
    """
    rows: list[list[str]] = []
    for line in lines:
        at = line.find(prefix)
        if at < 0:
            continue
        grid: list[str] = []
        for cell in line[at + len(prefix) :].split():
            if cell not in {".", "+", "@"}:
                break
            grid.append(cell)
        if len(grid) == GRID_COLS:
            rows.append(grid)
    for y, cells in enumerate(rows):
        if "@" in cells:
            return cells.index("@"), y, len(cells), len(rows)
    return None


def _full_axes(state: dict, **overrides: float) -> dict:
    axes = {name: float(state["axes"][name]) for name in wire.AXES}
    for name, value in overrides.items():
        lo, hi = (0.0, 1.0) if name in wire.TRIGGERS else (-1.0, 1.0)
        axes[name] = max(lo, min(hi, float(value)))
    return axes


def _cycle(current: str, options: tuple[str, ...]) -> str:
    index = options.index(current) if current in options else -1
    return options[(index + 1) % len(options)]


def dispatch(token: str, state: dict) -> dict | None:
    """Map a key token to one wire payload. None means the key is local-only.

    Quit and help are not wire commands; the caller handles ``q``, ``Q``,
    ``ESC``, and ``?`` before calling this.
    """
    press = {
        "a": "a",
        "b": "b",
        "x": "x",
        "y": "y",
        "[": "lb",
        "]": "rb",
        "g": "guide",
        "-": "back",
        "=": "start",
        ",": "l3",
        ".": "r3",
        "n": "m1",
        "m": "m2",
        "UP": "dpad_up",
        "DOWN": "dpad_down",
        "LEFT": "dpad_left",
        "RIGHT": "dpad_right",
    }
    toggle = {
        "A": "a",
        "B": "b",
        "X": "x",
        "Y": "y",
        "{": "lb",
        "}": "rb",
        "G": "guide",
        "_": "back",
        "+": "start",
        "<": "l3",
        ">": "r3",
        "N": "m1",
        "M": "m2",
    }
    nudge = {
        "w": ("ly", -0.25),
        "s": ("ly", 0.25),
        "f": ("lx", -0.25),
        "d": ("lx", 0.25),
        "i": ("ry", -0.25),
        "k": ("ry", 0.25),
        "j": ("rx", -0.25),
        "l": ("rx", 0.25),
        "z": ("lt", 0.25),
        "v": ("rt", 0.25),
    }
    snap = {
        "W": ("ly", -1.0),
        "S": ("ly", 1.0),
        "F": ("lx", -1.0),
        "D": ("lx", 1.0),
        "I": ("ry", -1.0),
        "K": ("ry", 1.0),
        "J": ("rx", -1.0),
        "L": ("rx", 1.0),
    }
    if token in press:
        return {"cmd": "press", "button": press[token], "ms": PRESS_MS}
    if token in toggle:
        name = toggle[token]
        return {"cmd": "set", "buttons": {name: 0 if state["buttons"][name] else 1}}
    if token in nudge:
        axis, delta = nudge[token]
        return {"cmd": "set", "axes": _full_axes(state, **{axis: state["axes"][axis] + delta})}
    if token in snap:
        axis, value = snap[token]
        return {"cmd": "set", "axes": _full_axes(state, **{axis: value})}
    if token == "Z":
        nxt = 0.0 if state["axes"]["lt"] >= 0.99 else 1.0
        return {"cmd": "set", "axes": _full_axes(state, lt=nxt)}
    if token == "V":
        nxt = 0.0 if state["axes"]["rt"] >= 0.99 else 1.0
        return {"cmd": "set", "axes": _full_axes(state, rt=nxt)}
    if token == "SPACE":
        return {"cmd": "set", "axes": {name: 0.0 for name in wire.AXES}}
    if token == "\\":
        return {"cmd": "set", "buttons": {name: 0 for name in wire.BUTTONS}}
    if token == "0":
        return {"cmd": "reset"}
    if token == "9":
        return {"cmd": "state"}
    if token == "1":
        return {"cmd": "mode", "mode": "dongle_24g"}
    if token == "2":
        return {"cmd": "mode", "mode": "bluetooth"}
    if token == "3":
        return {"cmd": "mode", "mode": "usb_c"}
    if token == "4":
        return {"cmd": "layout", "layout": _cycle(state["layout"], wire.LAYOUTS)}
    if token == "5":
        return {"cmd": "fault", "type": _cycle(state["fault"], wire.FAULTS)}
    if token == "6":
        return {"cmd": "remap", "m1": "dpad_left", "m2": "dpad_right"}
    if token == "7":
        return {"cmd": "remap", "m1": "a", "m2": "b"}
    return None


def demo_states() -> list[tuple[str, dict]]:
    """Scripted snapshots for --demo and the render self-check."""
    idle = wire.default_state()
    idle["connected"] = True
    idle["seq"] = 10

    face = wire.default_state()
    face["connected"] = True
    face["seq"] = 11
    face["buttons"]["a"] = 1
    face["buttons"]["b"] = 1
    face["axes"]["lt"] = 0.8
    face["rumble"]["left"] = 180

    corner = wire.default_state()
    corner["connected"] = True
    corner["seq"] = 12
    corner["axes"].update({"lx": 1.0, "ly": -1.0, "rx": -0.5, "ry": 0.5})
    corner["buttons"]["l3"] = 1
    corner["buttons"]["r3"] = 1

    fault = wire.default_state()
    fault["mode"] = "usb_c"
    fault["fault"] = "usbc_rumble_loop"
    fault["connected"] = True
    fault["uinput_active"] = True
    fault["hz"] = 1000
    fault["seq"] = 40
    fault["rumble"] = {"left": 255, "right": 255}
    fault["axes"]["rt"] = 1.0
    for name in ("lb", "rb", "m1", "m2", "dpad_up", "dpad_down", "dpad_left", "dpad_right"):
        fault["buttons"][name] = 1
    fault["turbo"] = {"button": "a", "speed": 12}
    fault["rgb"] = {"mode": "pulse", "color": "#f43f5e"}

    recovered = wire.default_state()
    recovered["mode"] = "dongle_24g"
    recovered["layout"] = "switch"
    recovered["fault"] = "none"
    recovered["connected"] = True
    recovered["uinput_active"] = False
    recovered["remap"] = {"m1": "a", "m2": "b"}
    recovered["seq"] = 41

    down = wire.default_state()
    down["mode"] = "bluetooth"
    down["fault"] = "disconnect"
    down["connected"] = False
    down["seq"] = 42

    return [
        ("idle dongle", idle),
        ("face A B and LT", face),
        ("sticks in the corners, L3 R3", corner),
        ("usb-c rumble fault", fault),
        ("dongle recovery, switch layout, remap A/B", recovered),
        ("bluetooth disconnect", down),
    ]


def run_demo() -> int:
    frames = demo_states()
    for index, (label, state) in enumerate(frames, start=1):
        print(f"--- demo {index}/{len(frames)}: {label} ---")
        print(render_pad(state), end="")
        print()
    return 0


def _check(errors: list[str], cond: bool, label: str) -> None:
    if not cond:
        errors.append(label)


def run_self_check() -> int:
    errors: list[str] = []

    try:
        import curses  # noqa: F401
    except ImportError as exc:
        errors.append(f"curses import: {exc}")

    frames = demo_states()
    by_label = dict(frames)
    idle_lines = render_lines(by_label["idle dongle"])
    idle = "\n".join(idle_lines)
    for needle in (
        "EasySMX-X15",
        "VID 045e",
        "PID 028e",
        "DONGLE 1a34:f517",
        "MODE dongle_24g",
        "LAYOUT pc_xinput",
        "POLL 1000 Hz",
        "RGB solid #22d3ee",
        "UINPUT no",
        "CONN yes",
        "TURBO off",
        "RUMBLE L ",
        "FAULT none",
        "LT Hall",
        "RT Hall",
        "L Hall stick",
        "R Hall stick",
        "(LB)",
        "(RB)",
        "(L3)",
        "(R3)",
        "(UP)",
        "(DOWN)",
        "(LEFT)",
        "(RIGHT)",
        "(Y)",
        "(X)",
        "(B)",
        "(A)",
        "(BACK)",
        "(GUIDE)",
        "(START)",
        "REAR PADDLES",
        "(M1)->dpad_left",
        "(M2)->dpad_right",
        "DPAD",
        "FACE",
    ):
        _check(errors, needle in idle, f"idle contains {needle!r}")

    widths = [len(line) for line in idle_lines]
    _check(errors, max(widths) <= 78, f"idle width {max(widths)} <= 78")
    _check(errors, len(idle_lines) <= 32, f"idle rows {len(idle_lines)} <= 32")

    center = marker_at(idle_lines, "L| ")
    _check(errors, center == (4, 2, GRID_COLS, GRID_ROWS), f"left stick center {center}")
    right_center = marker_at(idle_lines, "R| ")
    _check(errors, right_center == (4, 2, GRID_COLS, GRID_ROWS), f"right stick center {right_center}")

    face = "\n".join(render_lines(by_label["face A B and LT"]))
    _check(errors, "[A]" in face and "(A)" not in face, "pressed A uses brackets")
    _check(errors, "[B]" in face and "(B)" not in face, "pressed B uses brackets")
    _check(errors, "(X)" in face and "(Y)" in face, "idle X and Y stay parenthesized")
    _check(errors, "LT Hall " + _bar(0.8) in face, "LT bar tracks 0.8")
    _check(errors, "RUMBLE L " + _bar(180) in face, "rumble bar scales 0..255")

    corner_lines = render_lines(by_label["sticks in the corners, L3 R3"])
    corner = "\n".join(corner_lines)
    left_mark = marker_at(corner_lines, "L| ")
    right_mark = marker_at(corner_lines, "R| ")
    # lx +1, ly -1 -> top-right. rx -0.5 -> col 2, ry +0.5 -> row 3 of 5.
    _check(errors, left_mark is not None and left_mark[0] == 8 and left_mark[1] == 0, f"left corner {left_mark}")
    _check(
        errors,
        right_mark is not None and right_mark[0] == 2 and right_mark[1] == 3,
        f"right quadrant {right_mark}",
    )
    _check(errors, "LX +1.00  LY -1.00" in corner, "stick readout signs")
    _check(errors, "[L3]" in corner and "[R3]" in corner, "click indicators")

    fault_state = by_label["usb-c rumble fault"]
    fault = "\n".join(render_lines(fault_state))
    _check(errors, "MODE usb_c" in fault, "fault frame mode")
    _check(errors, "FAULT usbc_rumble_loop" in fault, "fault badge")
    _check(errors, "UINPUT yes" in fault, "uinput flag")
    _check(errors, "TURBO a@12" in fault, "turbo readout")
    _check(errors, "RGB pulse #f43f5e" in fault, "rgb indicator")
    _check(errors, "RT Hall " + ("#" * BAR_WIDTH) in fault, "RT full")
    _check(errors, "RUMBLE L " + ("#" * BAR_WIDTH) in fault, "rumble full")
    for token in ("[LB]", "[RB]", "[M1]", "[M2]", "[UP]", "[DOWN]", "[LEFT]", "[RIGHT]"):
        _check(errors, token in fault, f"fault frame {token}")

    recovered = "\n".join(render_lines(by_label["dongle recovery, switch layout, remap A/B"]))
    _check(errors, "MODE dongle_24g" in recovered and "LAYOUT switch" in recovered, "recovery header")
    _check(errors, "FAULT none" in recovered, "fault cleared in recovery frame")
    _check(errors, "(M1)->a" in recovered and "(M2)->b" in recovered, "remap targets")

    down = "\n".join(render_lines(by_label["bluetooth disconnect"]))
    _check(errors, "MODE bluetooth" in down and "CONN no" in down, "disconnect frame")
    _check(errors, "FAULT disconnect" in down, "disconnect badge")

    every = wire.default_state()
    for name in wire.BUTTONS:
        every["buttons"][name] = 1
    every_text = render_pad(every)
    for token in (
        "[A]",
        "[B]",
        "[X]",
        "[Y]",
        "[LB]",
        "[RB]",
        "[L3]",
        "[R3]",
        "[UP]",
        "[DOWN]",
        "[LEFT]",
        "[RIGHT]",
        "[BACK]",
        "[GUIDE]",
        "[START]",
        "[M1]",
        "[M2]",
    ):
        _check(errors, token in every_text, f"all-down {token}")

    # Two renders of the same snapshot match, including the trailing newline.
    _check(errors, render_pad(every) == render_pad(json.loads(json.dumps(every))), "render stable")

    state = wire.default_state()
    covered_buttons: set[str] = set()
    for token, button in (
        ("a", "a"),
        ("b", "b"),
        ("x", "x"),
        ("y", "y"),
        ("[", "lb"),
        ("]", "rb"),
        ("g", "guide"),
        ("-", "back"),
        ("=", "start"),
        (",", "l3"),
        (".", "r3"),
        ("n", "m1"),
        ("m", "m2"),
        ("UP", "dpad_up"),
        ("DOWN", "dpad_down"),
        ("LEFT", "dpad_left"),
        ("RIGHT", "dpad_right"),
    ):
        payload = dispatch(token, state)
        try:
            wire.validate_payload(payload)
        except wire.ContractError as exc:
            errors.append(f"press {token}: {exc}")
            continue
        _check(errors, payload == {"cmd": "press", "button": button, "ms": PRESS_MS}, f"press {token}")
        covered_buttons.add(button)
    _check(errors, covered_buttons == set(wire.BUTTONS), "every button has a press key")

    for token, button in (("A", "a"), ("{", "lb"), ("N", "m1"), (">", "r3")):
        payload = dispatch(token, state)
        wire.validate_payload(payload)
        _check(errors, payload["buttons"][button] == 1, f"toggle on {token}")
        wire.apply_local(state, payload)
        payload = dispatch(token, state)
        wire.validate_payload(payload)
        _check(errors, payload["buttons"][button] == 0, f"toggle off {token}")
        wire.apply_local(state, payload)

    nudged = dispatch("w", state)
    wire.validate_payload(nudged)
    _check(errors, nudged["axes"]["ly"] == -0.25, "w nudges ly up (SDL negative)")
    wire.apply_local(state, nudged)
    snapped = dispatch("D", state)
    wire.validate_payload(snapped)
    _check(errors, snapped["axes"]["lx"] == 1.0 and snapped["axes"]["ly"] == -0.25, "D snaps lx, keeps ly")
    wire.apply_local(state, snapped)
    centered = dispatch("SPACE", state)
    _check(errors, all(value == 0.0 for value in centered["axes"].values()), "space centers sticks")
    wire.apply_local(state, centered)

    armed = dispatch("Z", state)
    _check(errors, armed["axes"]["lt"] == 1.0, "Z pulls LT full")
    wire.apply_local(state, armed)
    released = dispatch("Z", state)
    _check(errors, released["axes"]["lt"] == 0.0, "Z releases LT")
    wire.apply_local(state, released)

    _check(errors, dispatch("1", state)["mode"] == "dongle_24g", "mode dongle")
    _check(errors, dispatch("2", state)["mode"] == "bluetooth", "mode bluetooth")
    _check(errors, dispatch("3", state)["mode"] == "usb_c", "mode usb_c")
    wire.apply_local(state, dispatch("4", state))
    _check(errors, state["layout"] == "switch", "layout toggles to switch")
    wire.apply_local(state, dispatch("4", state))
    _check(errors, state["layout"] == "pc_xinput", "layout toggles home")
    seen_faults = []
    for _ in wire.FAULTS:
        payload = dispatch("5", state)
        wire.apply_local(state, payload)
        seen_faults.append(state["fault"])
    _check(errors, seen_faults == ["usbc_rumble_loop", "disconnect", "none"], f"fault cycle {seen_faults}")
    remap = dispatch("6", state)
    _check(errors, remap == {"cmd": "remap", "m1": "dpad_left", "m2": "dpad_right"}, "DJ remap")
    wire.validate_payload(dispatch("7", state))
    wire.validate_payload(dispatch("0", state))
    wire.validate_payload(dispatch("9", state))
    _check(errors, dispatch("nope", state) is None, "unknown token is local")

    help_text = "\n".join(HELP_LINES)
    for needle in (
        "dongle_24g",
        "bluetooth",
        "usb_c",
        "layout",
        "fault",
        "remap",
        "M1",
        "M2",
        "L3",
        "R3",
        "dpad",
        "reset",
        "0.60",
    ):
        _check(errors, needle in help_text, f"help mentions {needle}")

    # Loopback against a private socket so the real sim path stays untouched.
    path = f"/tmp/easysmx-x15-ui-selfcheck-{os_pid()}.sock"
    reply_state = wire.default_state()
    reply_state["connected"] = True
    reply_state["seq"] = 7
    reply_state["buttons"]["a"] = 1
    server = _serve_once(path, {"ok": True, "state": reply_state})
    try:
        client = wire.WireClient(path, timeout=2.0)
        try:
            payload = {"cmd": "press", "button": "a", "ms": 40}
            reply = client.transact(payload)
        finally:
            client.close()
        _check(errors, reply.get("ok") is True, "loopback ok flag")
        shadow = wire.default_state()
        merged = wire.merge_state(shadow, reply)
        _check(errors, merged and shadow["buttons"]["a"] == 1, "loopback merges A")
        _check(errors, shadow["seq"] == 7 and shadow["connected"] is True, "loopback merges seq")
        ignored = wire.merge_state(shadow, {"ok": True})
        _check(errors, ignored is False and shadow["buttons"]["a"] == 1, "bare ack keeps state")
    except Exception as exc:  # noqa: BLE001 — self-check reports whatever the socket did
        errors.append(f"ipc loopback: {exc}")
    finally:
        server.close()
        wire.unlink_quiet(path)

    try:
        missing = wire.WireClient(path + ".absent", timeout=0.2)
        try:
            missing.transact({"cmd": "state"})
            errors.append("missing socket should fail")
        except wire.WireError:
            pass
        finally:
            missing.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"missing-socket check: {exc}")

    if errors:
        print(f"SELF-CHECK FAIL ({len(errors)})")
        for item in errors:
            print(f"  {item}")
        return 1
    print("SELF-CHECK OK")
    print(f"  frames {len(frames)}  buttons {len(wire.BUTTONS)}  help {len(HELP_LINES)} lines")
    print("  render, sticks, fault badge, remap, keys, and socket loopback passed")
    return 0


def os_pid() -> int:
    return __import__("os").getpid()


def _serve_once(path: str, reply: dict):
    """Tiny one-shot Unix server used by --self-check. Returns a closer."""
    wire.unlink_quiet(path)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.bind(path)
    sock.listen(1)
    sock.settimeout(2.0)

    def run() -> None:
        try:
            conn, _addr = sock.accept()
        except OSError:
            return
        try:
            fp = conn.makefile("rwb", buffering=0)
            line = fp.readline()
            if line:
                fp.write(json.dumps(reply).encode("ascii") + b"\n")
        finally:
            conn.close()

    thread = threading.Thread(target=run, daemon=True)
    thread.start()

    class _Closer:
        def close(self) -> None:
            try:
                sock.close()
            except OSError:
                pass
            thread.join(timeout=2.0)
            wire.unlink_quiet(path)

    return _Closer()


def _parse_udp(text: str) -> tuple[str, int]:
    if ":" not in text:
        raise wire.ContractError(f"udp must be host:port, got {text!r}")
    host, _, port_text = text.rpartition(":")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise wire.ContractError(f"udp port is not an int in {text!r}") from exc
    return host or wire.UDP_HOST, port


class _Session:
    def __init__(self, sock_path: str, timeout: float):
        self.client = wire.WireClient(sock_path, timeout=timeout)
        self.state = wire.default_state()
        self.lock = threading.Lock()
        self.status = f"link down  {sock_path}"
        self.commands: queue.Queue = queue.Queue()
        self.stop = threading.Event()
        self.holds: dict[str, float] = {}
        self.help = False
        self.sock_path = sock_path

    def submit(self, payload: dict) -> None:
        wire.validate_payload(payload)
        with self.lock:
            wire.apply_local(self.state, payload)
            if payload["cmd"] == "press":
                self.holds[payload["button"]] = time.monotonic() + payload["ms"] / 1000.0
            elif payload["cmd"] == "set" and "buttons" in payload:
                for name in payload["buttons"]:
                    self.holds.pop(name, None)
            elif payload["cmd"] == "reset":
                self.holds.clear()
        self.commands.put(payload)

    def expire_holds(self) -> None:
        now = time.monotonic()
        with self.lock:
            for name, expiry in list(self.holds.items()):
                if now >= expiry:
                    self.state["buttons"][name] = 0
                    del self.holds[name]

    def snapshot(self) -> tuple[dict, str, bool]:
        with self.lock:
            # deepcopy via default merge so the UI thread can render unlocked
            copy = wire.default_state()
            wire.merge_state(copy, self.state)
            # merge_state ignores plain copies of buttons that are already in
            # a full snapshot; copy fields explicitly to keep zeros.
            copy["buttons"] = dict(self.state["buttons"])
            copy["axes"] = dict(self.state["axes"])
            copy["rumble"] = dict(self.state["rumble"])
            copy["rgb"] = dict(self.state["rgb"])
            copy["remap"] = dict(self.state["remap"])
            copy["turbo"] = dict(self.state["turbo"])
            for key in (
                "model",
                "vid",
                "pid",
                "dongle",
                "mode",
                "layout",
                "connected",
                "hz",
                "seq",
                "fault",
                "uinput_active",
            ):
                copy[key] = self.state[key]
            return copy, self.status, self.help

    def writer(self) -> None:
        while not self.stop.is_set():
            try:
                payload = self.commands.get(timeout=0.4)
            except queue.Empty:
                if self.stop.is_set():
                    return
                payload = {"cmd": "state"}
            try:
                reply = self.client.transact(payload)
            except wire.WireError as exc:
                with self.lock:
                    self.status = str(exc)
                continue
            with self.lock:
                changed = wire.merge_state(self.state, reply)
                if reply.get("ok") is False or "error" in reply:
                    detail = reply.get("error", reply)
                    self.status = f"sim error {detail}"
                elif changed:
                    self.status = f"link up  seq {self.state['seq']}  {self.sock_path}"
                else:
                    self.status = f"link up  ack  {self.sock_path}"

    def udp_loop(self, host: str, port: int) -> None:
        try:
            sock = wire.bind_udp(host, port)
        except wire.WireError as exc:
            with self.lock:
                self.status = str(exc)
            return
        sock.settimeout(0.4)
        try:
            while not self.stop.is_set():
                try:
                    message = wire.recv_udp(sock)
                except wire.WireError as exc:
                    with self.lock:
                        self.status = str(exc)
                    continue
                if message is None:
                    continue
                with self.lock:
                    if wire.merge_state(self.state, message):
                        self.state["connected"] = bool(message.get("connected", self.state["connected"]))
                        self.status = f"udp {host}:{port}  seq {self.state['seq']}"
        finally:
            sock.close()


def _token_from_key(key: int, curses_mod) -> str | None:
    special = {
        curses_mod.KEY_UP: "UP",
        curses_mod.KEY_DOWN: "DOWN",
        curses_mod.KEY_LEFT: "LEFT",
        curses_mod.KEY_RIGHT: "RIGHT",
        ord(" "): "SPACE",
        27: "ESC",
    }
    for index in range(1, 13):
        special[getattr(curses_mod, f"KEY_F{index}")] = f"F{index}"
    if key in special:
        return special[key]
    if 0 < key < 256:
        return chr(key)
    return None


def _paint(stdscr, curses_mod, lines: list[str], fault: str) -> None:
    height, width = stdscr.getmaxyx()
    if height < 8 or width < 40:
        stdscr.erase()
        stdscr.addstr(0, 0, "resize"[: max(0, width - 1)])
        stdscr.refresh()
        return
    has_color = curses_mod.has_colors()
    if has_color:
        curses_mod.start_color()
        try:
            curses_mod.use_default_colors()
            bg = -1
        except curses_mod.error:
            bg = curses_mod.COLOR_BLACK
        curses_mod.init_pair(1, curses_mod.COLOR_CYAN, bg)
        curses_mod.init_pair(2, curses_mod.COLOR_GREEN, bg)
        curses_mod.init_pair(3, curses_mod.COLOR_RED, bg)
        curses_mod.init_pair(4, curses_mod.COLOR_YELLOW, bg)
    stdscr.erase()
    for row, line in enumerate(lines):
        if row >= height - 1:
            break
        text = line[: width - 1]
        attr = curses_mod.A_NORMAL
        if has_color and text.startswith("EasySMX"):
            attr = curses_mod.color_pair(1) | curses_mod.A_BOLD
        elif has_color and "FAULT " in text and fault != "none":
            attr = curses_mod.color_pair(3) | curses_mod.A_BOLD
        elif has_color and "RGB " in text:
            attr = curses_mod.color_pair(4)
        try:
            stdscr.addstr(row, 0, text, attr)
        except curses_mod.error:
            pass
        if "[" not in text or not has_color:
            continue
        # Recolor pressed widgets. addstr of slices keeps the rest as painted.
        start = 0
        while True:
            open_at = text.find("[", start)
            if open_at < 0:
                break
            close_at = text.find("]", open_at)
            if close_at < 0:
                break
            try:
                stdscr.addstr(
                    row,
                    open_at,
                    text[open_at : close_at + 1],
                    curses_mod.color_pair(2) | curses_mod.A_BOLD,
                )
            except curses_mod.error:
                pass
            start = close_at + 1
    stdscr.refresh()


def _interactive(stdscr, session: _Session, udp_text: str) -> None:
    import curses

    try:
        curses.curs_set(0)
    except curses.error:
        pass  # some ttys cannot hide the cursor
    stdscr.nodelay(True)
    stdscr.timeout(50)
    host, port = _parse_udp(udp_text)
    threading.Thread(target=session.writer, daemon=True).start()
    threading.Thread(target=session.udp_loop, args=(host, port), daemon=True).start()
    fkeys = {f"F{index}": action for index, action in enumerate(
        ("1", "2", "3", "4", "5", "6", "7"), start=1
    )}
    while True:
        session.expire_holds()
        state, status, showing_help = session.snapshot()
        if showing_help:
            body = list(HELP_LINES)
        else:
            body = render_lines(state)
        # 21 diagram rows + these two fit a 24-row terminal (last row stays unused).
        body.append(status)
        body.append("? help   q quit   0 reset   9 state")
        _paint(stdscr, curses, body, state["fault"])
        key = stdscr.getch()
        if key < 0:
            continue
        token = _token_from_key(key, curses)
        if token is None:
            continue
        if token in ("q", "Q", "ESC"):
            return
        if token == "?":
            with session.lock:
                session.help = not session.help
            continue
        token = fkeys.get(token, token)
        try:
            payload = dispatch(token, state)
        except wire.ContractError as exc:
            with session.lock:
                session.status = str(exc)
            continue
        if payload is None:
            with session.lock:
                session.status = f"unbound key {token!r}"
            continue
        try:
            session.submit(payload)
        except wire.ContractError as exc:
            with session.lock:
                session.status = str(exc)


def run_interactive(sock_path: str, timeout: float, udp_text: str) -> int:
    import curses

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("no TTY; rerun in a terminal, or pass --demo / --self-check", file=sys.stderr)
        return 2
    session = _Session(sock_path, timeout)
    try:
        curses.wrapper(lambda stdscr: _interactive(stdscr, session, udp_text))
    except KeyboardInterrupt:
        return 130
    finally:
        session.stop.set()
        session.client.close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="EasySMX X15 curses pad. UDP 127.0.0.1:45822, commands on the sim socket."
    )
    parser.add_argument("--demo", action="store_true", help="print offline frames and exit")
    parser.add_argument(
        "--self-check",
        action="store_true",
        help="render and key checks with no TTY and no sim",
    )
    parser.add_argument("--sock", default=wire.SOCK_PATH, help="Unix command socket")
    parser.add_argument(
        "--udp",
        default=f"{wire.UDP_HOST}:{wire.UDP_PORT}",
        help="host:port to bind for telemetry",
    )
    parser.add_argument("--timeout", type=float, default=0.4, help="per-command socket timeout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_check:
        code = run_self_check()
        if code != 0:
            return code
    if args.demo:
        return run_demo()
    if args.self_check:
        return 0
    return run_interactive(args.sock, args.timeout, args.udp)


if __name__ == "__main__":
    sys.exit(main())
