#!/usr/bin/env python3
"""Closed-loop invariant oracles for the EasySMX X15 simulator and xbox-dj-midi.

Wire contract (shared with the core daemon and the scenario player):
  Unix stream socket /tmp/easysmx-x15-sim.sock, one JSON object per line.
  UDP telemetry JSON to 127.0.0.1:45822.

The DJ invariants follow Spatial Console v3.8 in the sibling project
/home/slientbob/Projects/xbox-dj-midi (45-node LateNight graph, 3-stage library,
dual-volume swap, drop-cut combos, sync-off deck reset, relative CC 10 tempo/rate).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import random
import re
import socket
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional


SOCK_PATH = "/tmp/easysmx-x15-sim.sock"
UDP_HOST = "127.0.0.1"
UDP_PORT = 45822
XBOX_DJ_DEFAULT = "/home/slientbob/Projects/xbox-dj-midi"
ALSA_PORT = "Xbox DJ MIDI:Xbox DJ MIDI"

BUTTONS = (
    "a", "b", "x", "y", "lb", "rb", "back", "start", "guide",
    "l3", "r3", "dpad_up", "dpad_down", "dpad_left", "dpad_right", "m1", "m2",
)
STICK_AXES = ("lx", "ly", "rx", "ry")
TRIGGER_AXES = ("lt", "rt")
AXES = STICK_AXES + TRIGGER_AXES
MODES = ("dongle_24g", "bluetooth", "usb_c")
LAYOUTS = ("pc_xinput", "switch")
FAULTS = ("none", "usbc_rumble_loop", "disconnect")
COMMANDS = ("set", "press", "mode", "layout", "fault", "remap", "reset", "state", "turbo", "rgb")
# Cue + hotcues 1-8 are the holdable notes that must never stick after release.
# Hotcues 5-8 activate as notes 57..60.
HOLDABLE_NOTES = (37, 39, 40, 41, 42, 57, 58, 59, 60)
# Ultimate active-deck reset: EQ/filter -> 64, Volume -> 100, plus syncOff note 65.
# Gain (CC 1) and Rate (CC 10) are preserved and must not appear in the burst.
DECK_RESET_CC = {2: 64, 3: 64, 4: 64, 5: 64, 7: 100}
# Dual-volume lever swap multiplier (LB+RB+RightStick).
VOL_SWAP_MULT = 3.0
# HC1..4 clear as 51..54. HC5..8 clear as 61..64 (not contiguous).
HOTCUE_CLEAR_NOTES = (51, 52, 53, 54, 61, 62, 63, 64)
# Library stages match xboxdj::LibraryStage. Start opens Tracks.
LIB_OFF = 0
LIB_SIDEBAR = 1
LIB_TRACKS = 2
LIB_DECKPICK = 3
# Bumper scratch: engage outside this radius, keep tracking down to the release radius.
SCRATCH_ENGAGE_RADIUS = 0.45
SCRATCH_RELEASE_RADIUS = 0.35
SCRATCH_TICKS_PER_RAD = 128.0 / (2.0 * math.pi)
HALL_STICK_RAW = (-32768, 32767)
HALL_TRIGGER_RAW = (0, 32767)

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
NOTE_RE = re.compile(r"Note (on|off)\s+(\d+), note (\d+), velocity (\d+)")
CC_RE = re.compile(r"Control change\s+(\d+), controller (\d+), value (\d+)")


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------

@dataclass
class OracleResult:
    name: str
    status: str  # pass | fail | skip
    detail: str = ""
    remediation: str = ""
    reproducer: Optional[dict] = None
    evidence: dict = field(default_factory=dict)
    duration_ms: int = 0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "status": self.status,
            "detail": self.detail,
            "remediation": self.remediation,
            "reproducer": self.reproducer,
            "evidence": _trim(self.evidence),
            "duration_ms": self.duration_ms,
        }


def _trim(obj: Any, limit: int = 4000) -> Any:
    """Keep report evidence small enough to read without dropping counters."""
    def clip(value: Any) -> Any:
        if isinstance(value, str) and len(value) > 700:
            return value[:700] + "...(truncated)"
        if isinstance(value, list) and len(value) > 8:
            return [clip(item) for item in value[:8]]
        if isinstance(value, dict):
            return {key: clip(item) for key, item in value.items()}
        return value

    clipped = clip(obj)
    try:
        raw = json.dumps(clipped, default=str)
    except TypeError:
        raw = str(clipped)
    if len(raw) <= limit:
        return clipped
    return {"truncated": True, "preview": raw[:limit]}


def _result(name: str, status: str, detail: str = "", remediation: str = "",
            reproducer: Optional[dict] = None, evidence: Optional[dict] = None,
            started: Optional[float] = None) -> OracleResult:
    dur = int((time.perf_counter() - started) * 1000) if started is not None else 0
    return OracleResult(name, status, detail, remediation, reproducer, evidence or {}, dur)


# ---------------------------------------------------------------------------
# MIDI event helpers and invariant checkers
# ---------------------------------------------------------------------------

def parse_aseqdump(text: str) -> list[dict]:
    """Parse `aseqdump` text into {type, ch, data1, data2} events.

    Channel is 0-based, matching the mapper (aseqdump prints 0-based too).
    """
    events = []
    for line in text.splitlines():
        m = NOTE_RE.search(line)
        if m:
            kind, ch, note, vel = m.groups()
            events.append({
                "type": "note_on" if kind == "on" else "note_off",
                "ch": int(ch),
                "data1": int(note),
                "data2": int(vel),
            })
            continue
        m = CC_RE.search(line)
        if m:
            ch, cc, val = m.groups()
            events.append({
                "type": "cc",
                "ch": int(ch),
                "data1": int(cc),
                "data2": int(val),
            })
    return events


def events_to_capture_json(events: list[dict]) -> dict:
    """Shape expected by tests/test_mixxx_mapping.mjs."""
    out = []
    for e in events:
        if e["type"] == "note_on":
            status = 0x90 | int(e["ch"])
        elif e["type"] == "note_off":
            status = 0x80 | int(e["ch"])
        else:
            status = 0xB0 | int(e["ch"])
        out.append({"status": status, "data1": int(e["data1"]), "data2": int(e["data2"])})
    return {"events": out}


def stuck_note_issues(events: Iterable[dict], notes: Optional[Iterable[int]] = None,
                      channels: Optional[Iterable[int]] = None) -> list[str]:
    """Running NoteOn/NoteOff balance. A positive balance at the end is a stuck note."""
    wanted = set(notes) if notes is not None else None
    chs = set(channels) if channels is not None else None
    bal: dict[tuple[int, int], int] = {}
    issues = []
    for i, e in enumerate(events):
        if e.get("type") not in ("note_on", "note_off"):
            continue
        note = int(e["data1"])
        ch = int(e["ch"])
        if wanted is not None and note not in wanted:
            continue
        if chs is not None and ch not in chs:
            continue
        key = (ch, note)
        bal[key] = bal.get(key, 0)
        if e["type"] == "note_on":
            bal[key] += 1
        else:
            bal[key] -= 1
            if bal[key] < 0:
                issues.append(f"NoteOff without NoteOn at event {i}: ch{ch} note {note}")
                bal[key] = 0
    for (ch, note), open_count in sorted(bal.items()):
        if open_count > 0:
            issues.append(f"stuck NoteOn ch{ch} note {note} still open ({open_count})")
    return issues


def _has_sync_off_pulse(events: list[dict], after_idx: int, ch: int) -> bool:
    """True when note 65 (syncOff) pulses NoteOn+NoteOff once right after a reset burst."""
    if after_idx + 1 >= len(events):
        return False
    on, off = events[after_idx], events[after_idx + 1]
    return (
        on.get("type") == "note_on"
        and int(on["ch"]) == ch
        and int(on["data1"]) == 65
        and off.get("type") == "note_off"
        and int(off["ch"]) == ch
        and int(off["data1"]) == 65
    )


def _reset_slice(window: list[dict], start: int) -> Optional[tuple[dict[int, int], int]]:
    """Controllers from start through the first complete 5-CC reset and its end offset, or None.

    The slice stops before Gain (CC 1) and Rate (CC 10). A slice that begins
    immediately after CC 1 or CC 10 is not a separate burst: that controller
    belongs to the burst and rejects it.
    """
    if start > 0 and int(window[start - 1]["data1"]) in (1, 10):
        return None
    got: dict[int, int] = {}
    for offset, ev in enumerate(window[start:], start=start):
        cc = int(ev["data1"])
        if cc in (1, 10):
            return None
        got[cc] = int(ev["data2"])
        if set(got) == set(DECK_RESET_CC) and all(
            got.get(want) == val for want, val in DECK_RESET_CC.items()
        ):
            return got, offset + 1
    return None


def find_ultimate_resets(events: list[dict]) -> list[dict]:
    """Same-channel CC runs that force the 5 deck knobs (Volume 100) then pulse syncOff (65).

    Gain (CC 1) and Rate (CC 10) are not part of the reset. A run whose map
    includes CC 1 or CC 10 is rejected, including a 5-CC suffix that starts
    immediately after CC 1 or CC 10. Note 65 (syncOff) must pulse NoteOn+NoteOff
    once on the same channel right after the burst.
    """
    found = []
    i = 0
    n = len(events)
    while i < n:
        e = events[i]
        if e.get("type") != "cc":
            i += 1
            continue
        ch = int(e["ch"])
        window = []
        j = i
        while j < n and events[j].get("type") == "cc" and int(events[j]["ch"]) == ch:
            window.append(events[j])
            j += 1
        got: dict[int, int] = {}
        for ev in window:
            got[int(ev["data1"])] = int(ev["data2"])
        if (
            1 not in got
            and 10 not in got
            and set(got) == set(DECK_RESET_CC)
            and all(got.get(cc) == val for cc, val in DECK_RESET_CC.items())
            and _has_sync_off_pulse(events, j, ch)
        ):
            found.append({
                "channel": ch,
                "index": i,
                "count": len(window),
                "values": got,
                "sync_off": True,
            })
        else:
            for start in range(len(window)):
                res = _reset_slice(window, start)
                if res is not None:
                    slice_got, end_offset = res
                    if _has_sync_off_pulse(events, i + end_offset, ch):
                        found.append({
                            "channel": ch,
                            "index": i + start,
                            "count": len(slice_got),
                            "values": slice_got,
                            "sync_off": True,
                        })
                        break
        i = j if j > i else i + 1
    return found


def hotcue_clear_issues(events: list[dict], require_all: bool = False,
                        channel: Optional[int] = None) -> list[str]:
    """Notes 51-54 and 61-64 are one-shot clear pulses: NoteOn count must equal NoteOff count."""
    issues = []
    channels = (channel,) if channel is not None else (0, 1)
    seen = 0
    for ch in channels:
        for note in HOTCUE_CLEAR_NOTES:
            ons = sum(1 for e in events if e.get("type") == "note_on" and int(e["ch"]) == ch and int(e["data1"]) == note)
            offs = sum(1 for e in events if e.get("type") == "note_off" and int(e["ch"]) == ch and int(e["data1"]) == note)
            seen += ons
            if ons != offs:
                issues.append(f"hotcue clear ch{ch} note {note}: NoteOn {ons} vs NoteOff {offs}")
            if ons > 0:
                # A clear is a pulse, velocity 127 then 0. Flag a bare NoteOn with no zero NoteOff.
                if offs < ons:
                    issues.append(f"hotcue clear ch{ch} note {note} missing NoteOff")
    if require_all:
        for note in HOTCUE_CLEAR_NOTES:
            ons = sum(1 for e in events if e.get("type") == "note_on" and int(e["data1"]) == note)
            if ons < 1:
                issues.append(f"missing R3 hotcue clear note {note}")
    elif seen < 1:
        issues.append("no R3 hotcue clear notes 51-54 or 61-64 in the capture")
    return issues


def _is_x_track_load(event: dict) -> bool:
    """Deck-channel note 44 that came from releasing X, not from DeckPick A.

    SpecMapper tags the X-release pulse with x_load=True and the DeckPick load
    with x_load=False. Untagged note 44 (planted fixtures, ALSA captures) still counts.
    Channel 2 note 44 is library browse and is ignored.
    """
    if event.get("type") != "note_on" or int(event.get("data1", -1)) != 44:
        return False
    if int(event.get("ch", -1)) not in (0, 1):
        return False
    if "x_load" in event:
        return bool(event["x_load"])
    return True


def x_load_violations(frames: list[tuple[bool, bool, list[dict]]]) -> list[str]:
    """X release after loop double/halve must not emit Track Load (note 44, ch 0 or 1).

    Each frame is (x_before, x_after, events).
    Loop double/halve are notes 48/49 on the deck channel. The same note numbers
    on channel 2 are library focus and do not arm this check.
    """
    issues = []
    loop_used = False
    for index, (before, after, events) in enumerate(frames):
        if after and not before:
            loop_used = False
        if after and any(
            e.get("type") == "note_on" and int(e["data1"]) in (48, 49) and int(e["ch"]) in (0, 1)
            for e in events
        ):
            loop_used = True
        if before and not after and loop_used:
            bad = [e for e in events if _is_x_track_load(e)]
            if bad:
                issues.append(
                    f"frame {index}: X release after loop resize fired Track Load note 44 "
                    f"on ch{bad[0]['ch']}"
                )
    return issues


def parse_self_test_report(text: str) -> list[dict]:
    """Pull CHECK rows out of `xbox-dj-midi --self-test` stdout."""
    clean = ANSI_RE.sub("", text)
    rows = []
    for line in clean.splitlines():
        stripped = line.rstrip()
        if stripped.endswith("PASS") or stripped.endswith("FAIL"):
            if stripped.startswith("CHECK") or set(stripped) <= set("- "):
                continue
            name = line[:44].strip()
            if not name or name.startswith("---"):
                continue
            rows.append({"name": name, "ok": stripped.endswith("PASS"), "line": stripped[:240]})
    return rows


def _named_checks(rows: list[dict], pred: Callable[[str], bool]) -> list[dict]:
    return [r for r in rows if pred(r["name"])]


# ---------------------------------------------------------------------------
# Spec mapper (Spatial Console v3.8, 45 nodes, 3-stage library, vol swap, drop cuts,
# relative CC 10 tempo/rate). Used to score scripted motifs and to shrink a controller
# sequence when an invariant fails. The C++ mapper in xbox-dj-midi remains the
# implementation under test via ctest / --self-test.
# ---------------------------------------------------------------------------

def _node(name, deck, knob, ch, cc, note, default, horizontal, up, down, left, right, mirror):
    return {
        "name": name, "deck": deck, "knob": knob, "ch": ch, "cc": cc, "note": note,
        "default": default, "horizontal": horizontal,
        "up": up, "down": down, "left": left, "right": right, "mirror": mirror,
    }


# Neighbor fields use None as the graph boundary. CROSSFADER.up is dynamic.
NODES = {
    n["name"]: n for n in (
        _node("D1_CUE", 1, False, 0, 0, 37, 0, False, None, "D1_PLAY", None, "D1_START", "D2_CUE"),
        _node("D1_PLAY", 1, False, 0, 0, 36, 0, False, "D1_CUE", None, None, "D1_HC5", "D2_PLAY"),
        _node("D1_HC1", 1, False, 0, 0, 39, 0, False, None, "D1_HC5", "D1_START", "D1_HC2", "D2_HC1"),
        _node("D1_HC2", 1, False, 0, 0, 40, 0, False, None, "D1_HC6", "D1_HC1", "D1_HC3", "D2_HC2"),
        _node("D1_HC3", 1, False, 0, 0, 41, 0, False, None, "D1_HC7", "D1_HC2", "D1_HC4", "D2_HC3"),
        _node("D1_HC4", 1, False, 0, 0, 42, 0, False, "D1_SYNC", "D1_HC8", "D1_HC3", "D1_RATE", "D2_HC4"),
        _node("D1_SYNC", 1, False, 0, 0, 38, 0, False, None, "D1_RATE", "D1_HC4", "D1_EQ_HIGH", "D2_SYNC"),
        _node("D1_RATE", 1, True, 0, 10, 0, 64, False, "D1_SYNC", "D1_PLAY", "D1_HC4", "D1_EQ_MID", "D2_RATE"),
        _node("D1_EQ_HIGH", 1, True, 0, 2, 0, 64, False, None, "D1_EQ_MID", "D1_SYNC", "D1_GAIN", "D2_EQ_HIGH"),
        _node("D1_EQ_MID", 1, True, 0, 3, 0, 64, False, "D1_EQ_HIGH", "D1_EQ_LOW", "D1_RATE", "D1_VOL", "D2_EQ_MID"),
        _node("D1_EQ_LOW", 1, True, 0, 4, 0, 64, False, "D1_EQ_MID", "D1_FILTER", "D1_RATE", "D1_VOL", "D2_EQ_LOW"),
        _node("D1_FILTER", 1, True, 0, 5, 0, 64, False, "D1_EQ_LOW", None, "D1_RATE", "CROSSFADER", "D2_FILTER"),
        _node("D1_GAIN", 1, True, 0, 1, 0, 64, False, None, "D1_VOL", "D1_EQ_HIGH", "D1_PFL", "D2_GAIN"),
        _node("D1_PFL", 1, False, 0, 0, 43, 0, False, None, "D1_VOL", "D1_GAIN", "D2_PFL", "D2_PFL"),
        _node("D1_VOL", 1, True, 0, 7, 0, 100, False, "D1_GAIN", "CROSSFADER", "D1_EQ_LOW", "D2_VOL", "D2_VOL"),
        _node("CROSSFADER", 0, True, 2, 8, 0, 64, True, None, None, "D1_FILTER", "D2_FILTER", "CROSSFADER"),
        _node("D2_PFL", 2, False, 1, 0, 43, 0, False, None, "D2_VOL", "D1_PFL", "D2_GAIN", "D1_PFL"),
        _node("D2_GAIN", 2, True, 1, 1, 0, 64, False, None, "D2_VOL", "D2_PFL", "D2_EQ_HIGH", "D1_GAIN"),
        _node("D2_VOL", 2, True, 1, 7, 0, 100, False, "D2_GAIN", "CROSSFADER", "D1_VOL", "D2_EQ_LOW", "D1_VOL"),
        _node("D2_EQ_HIGH", 2, True, 1, 2, 0, 64, False, None, "D2_EQ_MID", "D2_GAIN", "MASTER_MAIN", "D1_EQ_HIGH"),
        _node("D2_EQ_MID", 2, True, 1, 3, 0, 64, False, "D2_EQ_HIGH", "D2_EQ_LOW", "D2_VOL", "MASTER_MAIN", "D1_EQ_MID"),
        _node("D2_EQ_LOW", 2, True, 1, 4, 0, 64, False, "D2_EQ_MID", "D2_FILTER", "D2_VOL", "MASTER_HEAD", "D1_EQ_LOW"),
        _node("D2_FILTER", 2, True, 1, 5, 0, 64, False, "D2_EQ_LOW", None, "CROSSFADER", "MASTER_HEAD", "D1_FILTER"),
        _node("MASTER_MAIN", 0, True, 2, 1, 0, 64, False, None, "MASTER_HEAD", "D2_EQ_HIGH", "MASTER_BAL", "MASTER_MAIN"),
        _node("MASTER_BAL", 0, True, 2, 4, 0, 64, True, None, "MASTER_HMIX", "MASTER_MAIN", "D2_CUE", "MASTER_BAL"),
        _node("MASTER_HEAD", 0, True, 2, 2, 0, 64, False, "MASTER_MAIN", None, "D2_EQ_LOW", "MASTER_HMIX", "MASTER_HEAD"),
        _node("MASTER_HMIX", 0, True, 2, 5, 0, 64, True, "MASTER_BAL", None, "MASTER_HEAD", "D2_PLAY", "MASTER_HMIX"),
        _node("D2_CUE", 2, False, 1, 0, 37, 0, False, None, "D2_PLAY", "MASTER_BAL", "D2_START", "D1_CUE"),
        _node("D2_PLAY", 2, False, 1, 0, 36, 0, False, "D2_CUE", None, "MASTER_HMIX", "D2_HC5", "D1_PLAY"),
        _node("D2_HC1", 2, False, 1, 0, 39, 0, False, None, "D2_HC5", "D2_START", "D2_HC2", "D1_HC1"),
        _node("D2_HC2", 2, False, 1, 0, 40, 0, False, None, "D2_HC6", "D2_HC1", "D2_HC3", "D1_HC2"),
        _node("D2_HC3", 2, False, 1, 0, 41, 0, False, None, "D2_HC7", "D2_HC2", "D2_HC4", "D1_HC3"),
        _node("D2_HC4", 2, False, 1, 0, 42, 0, False, "D2_SYNC", "D2_HC8", "D2_HC3", "D2_RATE", "D1_HC4"),
        _node("D2_SYNC", 2, False, 1, 0, 38, 0, False, None, "D2_RATE", "D2_HC4", None, "D1_SYNC"),
        _node("D2_RATE", 2, True, 1, 10, 0, 64, False, "D2_SYNC", "D2_PLAY", "D2_HC4", None, "D1_RATE"),
        _node("D1_START", 1, False, 0, 0, 50, 0, False, "D1_CUE", "D1_PLAY", "D1_PLAY", "D1_HC1", "D2_START"),
        _node("D2_START", 2, False, 1, 0, 50, 0, False, "D2_CUE", "D2_PLAY", "D2_PLAY", "D2_HC1", "D1_START"),
        _node("D1_HC5", 1, False, 0, 0, 57, 0, False, "D1_HC1", None, "D1_PLAY", "D1_HC6", "D2_HC5"),
        _node("D1_HC6", 1, False, 0, 0, 58, 0, False, "D1_HC2", None, "D1_HC5", "D1_HC7", "D2_HC6"),
        _node("D1_HC7", 1, False, 0, 0, 59, 0, False, "D1_HC3", None, "D1_HC6", "D1_HC8", "D2_HC7"),
        _node("D1_HC8", 1, False, 0, 0, 60, 0, False, "D1_HC4", None, "D1_HC7", "D1_RATE", "D2_HC8"),
        _node("D2_HC5", 2, False, 1, 0, 57, 0, False, "D2_HC1", None, "D2_PLAY", "D2_HC6", "D1_HC5"),
        _node("D2_HC6", 2, False, 1, 0, 58, 0, False, "D2_HC2", None, "D2_HC5", "D2_HC7", "D1_HC6"),
        _node("D2_HC7", 2, False, 1, 0, 59, 0, False, "D2_HC3", None, "D2_HC6", "D2_HC8", "D1_HC7"),
        _node("D2_HC8", 2, False, 1, 0, 60, 0, False, "D2_HC4", None, "D2_HC7", "D2_RATE", "D1_HC8"),
    )
}


class Pad:
    """One gamepad frame. Sticks are SDL-style: up/left is negative."""

    __slots__ = (
        "a", "b", "x", "y", "lb", "rb", "start", "back", "l3", "r3",
        "dpad_up", "dpad_down", "dpad_left", "dpad_right",
        "leftx", "lefty", "rightx", "righty", "lt", "rt",
    )

    def __init__(self):
        for name in self.__slots__:
            setattr(self, name, False if name in {
                "a", "b", "x", "y", "lb", "rb", "start", "back", "l3", "r3",
                "dpad_up", "dpad_down", "dpad_left", "dpad_right",
            } else 0.0)

    def clone(self) -> "Pad":
        other = Pad()
        for name in self.__slots__:
            setattr(other, name, getattr(self, name))
        return other


class SpecMapper:
    """Faithful subset of xboxdj::Mapper::update for oracle motifs and fuzz."""

    def __init__(self):
        self.deadzone = 0.12
        self.curve = 1.6
        self.relative_step = 0.025
        self.nav_threshold = 0.60
        self.nav_initial_delay_ms = 380
        self.nav_repeat_ms = 160
        self.reset()

    def reset(self) -> None:
        self.focus = "CROSSFADER"
        self.active_deck = 1
        self.nav_active = False
        self.nav_axis = 0
        self.nav_sign = 0
        self.nav_timer_ms = 0
        self.hold_a = {"held": False, "ch": -1, "note": 0}
        self.hold_b = {"held": False, "ch": -1, "note": 0}
        self.hold_y = {"held": False, "ch": -1, "note": 0}
        self.x_held = False
        self.x_deck = 1
        self.x_used_for_loop = False
        self.loop_sign = 0
        self.loop_timer_ms = 0
        self.prev = {k: False for k in (
            "a", "r3", "x", "y", "start", "back", "l3",
            "dpad_up", "dpad_down", "dpad_left", "dpad_right",
        )}
        self.lb_held = False
        self.rb_held = False
        self.bumper_chord = False
        self.lb_used = False
        self.rb_used = False
        self.vol_swap_active = False
        self.library_stage = LIB_OFF
        self.library_deck = 1
        self.b_swallowed = False
        self.y_swallowed = False
        self.hold_start = {"held": False, "ch": -1, "note": 0}
        self.hold_back = {"held": False, "ch": -1, "note": 0}
        self.hold_hc_up = {"held": False, "ch": -1, "note": 0}
        self.hold_hc_down = {"held": False, "ch": -1, "note": 0}
        self.scratch_deck = 0
        self.scratch_stick = 0
        self.scratch_angle_valid = False
        self.scratch_last_angle = 0.0
        self.scratch_accum = 0.0
        self.rate_accum = [0.0, 0.0]
        self.knobs: dict[tuple[int, int], dict] = {}
        self.last_event = ""
        for node in NODES.values():
            if node["knob"]:
                self.knobs[(node["ch"], node["cc"])] = {"value": float(node["default"]), "sent": int(node["default"])}

    def knob_value(self, ch: int, cc: int) -> int:
        slot = self.knobs.get((ch, cc))
        return 0 if slot is None else int(slot["sent"])

    def _shape_stick(self, v: float) -> float:
        a = abs(v)
        if a <= self.deadzone:
            return 0.0
        n = (a - self.deadzone) / (1.0 - self.deadzone)
        sign = 1.0 if v > 0 else -1.0
        return sign * (n ** self.curve)

    def _shape_trigger(self, t: float) -> float:
        if t <= self.deadzone:
            return 0.0
        n = (t - self.deadzone) / (1.0 - self.deadzone)
        return n ** self.curve

    def _emit_cc(self, out, ch, cc, value, slot):
        value = 0 if value < 0 else 127 if value > 127 else int(value)
        if value == slot["sent"]:
            return
        slot["sent"] = value
        out.append({"type": "cc", "ch": ch, "data1": cc, "data2": value})

    def _update_hold(self, hold, pressed, ch, note, out):
        if pressed and not hold["held"]:
            hold["held"] = True
            hold["ch"] = ch
            hold["note"] = note
            out.append({"type": "note_on", "ch": ch, "data1": note, "data2": 127})
        elif not pressed and hold["held"]:
            out.append({"type": "note_off", "ch": hold["ch"], "data1": hold["note"], "data2": 0})
            hold["held"] = False

    def _emit_loop_size(self, out, sign):
        note = 48 if sign < 0 else 49
        ch = self.x_deck - 1
        out.append({"type": "note_on", "ch": ch, "data1": note, "data2": 127})
        out.append({"type": "note_off", "ch": ch, "data1": note, "data2": 0})
        self.x_used_for_loop = True

    def _set_focus(self, name: str) -> None:
        self.focus = name
        deck = NODES[name]["deck"]
        if deck in (1, 2):
            self.active_deck = deck

    def _up_of(self, name: str):
        if name == "CROSSFADER":
            return "D2_VOL" if self.active_deck == 2 else "D1_VOL"
        return NODES[name]["up"]

    def _neighbor(self, name, axis, sign):
        node = NODES[name]
        if axis == 1:
            return node["right"] if sign > 0 else node["left"]
        return node["down"] if sign > 0 else self._up_of(name)

    def _move_nav(self, axis, sign):
        target = self._neighbor(self.focus, axis, sign)
        if target is None:
            return
        self._set_focus(target)

    def _hotcue_index(self, name: str) -> Optional[int]:
        """0-based hotcue index. HC1 -> 0 ... HC8 -> 7."""
        if name.startswith("D1_HC") or name.startswith("D2_HC"):
            return int(name[-1]) - 1
        return None

    def _mark_override_used(self, ovr: int) -> None:
        if ovr == 1:
            self.lb_used = True
        elif ovr == 2:
            self.rb_used = True

    def _end_scratch(self, out: list[dict]) -> None:
        if self.scratch_deck == 0:
            return
        out.append({
            "type": "note_off", "ch": self.scratch_deck - 1, "data1": 56, "data2": 0,
        })
        self.scratch_deck = 0
        self.scratch_stick = 0
        self.scratch_angle_valid = False
        self.scratch_accum = 0.0

    def _apply_circular_scratch(self, pad: Pad, ovr: int, out: list[dict]) -> None:
        """LB/RB plus a stick past the engage radius. CCW is forward (CC 11 > 64)."""
        r_l = math.hypot(pad.leftx, pad.lefty)
        r_r = math.hypot(pad.rightx, pad.righty)
        if self.scratch_deck != 0 and self.scratch_deck != ovr:
            self._end_scratch(out)

        def stick_xy(stick: int) -> tuple[float, float]:
            if stick == 1:
                return float(pad.leftx), float(pad.lefty)
            return float(pad.rightx), float(pad.righty)

        if self.scratch_deck == 0:
            if r_l >= SCRATCH_ENGAGE_RADIUS or r_r >= SCRATCH_ENGAGE_RADIUS:
                self.scratch_stick = 2 if r_r > r_l else 1
                self.scratch_deck = ovr
                self._mark_override_used(ovr)
                sx, sy = stick_xy(self.scratch_stick)
                self.scratch_last_angle = math.atan2(sy, sx)
                self.scratch_angle_valid = True
                self.scratch_accum = 0.0
                out.append({"type": "note_on", "ch": ovr - 1, "data1": 56, "data2": 127})
                self.last_event = "SCRATCH D2" if ovr == 2 else "SCRATCH D1"
            return

        sr = r_l if self.scratch_stick == 1 else r_r
        if sr < SCRATCH_RELEASE_RADIUS:
            self.scratch_angle_valid = False
            self.scratch_accum = 0.0
            other = 2 if self.scratch_stick == 1 else 1
            other_r = r_l if other == 1 else r_r
            if other_r >= SCRATCH_ENGAGE_RADIUS:
                self.scratch_stick = other
                sx, sy = stick_xy(self.scratch_stick)
                self.scratch_last_angle = math.atan2(sy, sx)
                self.scratch_angle_valid = True
            return

        sx, sy = stick_xy(self.scratch_stick)
        theta = math.atan2(sy, sx)
        if not self.scratch_angle_valid:
            self.scratch_last_angle = theta
            self.scratch_angle_valid = True
            self.scratch_accum = 0.0
            return
        # (-pi, pi]. CCW (dtheta < 0) is forward; CW is rewind.
        dtheta = math.remainder(theta - self.scratch_last_angle, 2.0 * math.pi)
        self.scratch_accum += (-dtheta) * SCRATCH_TICKS_PER_RAD
        delta = int(math.trunc(self.scratch_accum))
        if delta != 0:
            self.scratch_accum -= float(delta)
            delta = max(-63, min(63, delta))
            out.append({
                "type": "cc", "ch": ovr - 1, "data1": 11, "data2": 64 + delta,
            })
        self.scratch_last_angle = theta

    def _library_on(self) -> bool:
        return self.library_stage != LIB_OFF

    def _reset_nav(self) -> None:
        self.nav_active = False
        self.nav_axis = 0
        self.nav_sign = 0
        self.nav_timer_ms = 0

    def _pulse(self, out: list[dict], ch: int, note: int, x_load: Optional[bool] = None) -> None:
        event = {"type": "note_on", "ch": ch, "data1": note, "data2": 127}
        if x_load is not None:
            event["x_load"] = x_load
        out.append(event)
        out.append({"type": "note_off", "ch": ch, "data1": note, "data2": 0})

    def _stick_axis(self, pad: Pad) -> tuple[int, int]:
        """Dominant left-stick axis. 1 = horizontal, 2 = vertical. sign -1 = up/left."""
        ax = abs(pad.leftx)
        ay = abs(pad.lefty)
        if ax < self.nav_threshold and ay < self.nav_threshold:
            return 0, 0
        if ax >= ay:
            return 1, (1 if pad.leftx > 0 else -1)
        return 2, (1 if pad.lefty > 0 else -1)

    def _enter_library(self, out: list[dict]) -> None:
        if self.hold_y["held"]:
            self._update_hold(self.hold_y, False, 0, 0, out)
        self._end_scratch(out)
        self.library_stage = LIB_TRACKS
        self.library_deck = self.active_deck
        self._reset_nav()
        self._pulse(out, 2, 48)
        self.last_event = "LIBRARY D2" if self.active_deck == 2 else "LIBRARY D1"

    def _drop_cut(self, out: list[dict], use_hotcue1: bool) -> None:
        from_deck = self.x_deck
        to_deck = 2 if from_deck == 1 else 1
        from_ch = from_deck - 1
        to_ch = to_deck - 1
        self.x_used_for_loop = True  # prevent Track Load (note 44) on X release

        kf = self.knobs[(from_ch, 7)]
        kf["value"] = 0.0
        kf["sent"] = 0
        out.append({"type": "cc", "ch": from_ch, "data1": 7, "data2": 0})

        kt = self.knobs[(to_ch, 7)]
        kt["value"] = 100.0
        kt["sent"] = 100
        out.append({"type": "cc", "ch": to_ch, "data1": 7, "data2": 100})

        kx = self.knobs[(2, 8)]
        kx["value"] = 64.0
        kx["sent"] = 64
        out.append({"type": "cc", "ch": 2, "data1": 8, "data2": 64})

        self._pulse(out, to_ch, 67 if use_hotcue1 else 66)

        cur = NODES[self.focus]
        if cur["deck"] == from_deck and cur["mirror"]:
            self._set_focus(cur["mirror"])
        else:
            self._set_focus("D2_VOL" if to_deck == 2 else "D1_VOL")

        self.last_event = (
            ("DROP HC1 D2" if to_deck == 2 else "DROP HC1 D1")
            if use_hotcue1
            else ("DROP->D2" if to_deck == 2 else "DROP->D1")
        )

    def _emit_library_step(self, out: list[dict], axis: int, sign: int) -> None:
        if self.library_stage == LIB_SIDEBAR:
            if axis == 1:
                self._pulse(out, 2, 51 if sign < 0 else 52)
            else:
                self._pulse(out, 2, 44 if sign < 0 else 45)
            return
        if self.library_stage == LIB_TRACKS:
            if axis == 1:
                if sign < 0:
                    self.library_stage = LIB_SIDEBAR
                    self._pulse(out, 2, 49)
                    self.last_event = "LIBRARY SIDEBAR"
                else:
                    self._pulse(out, 2, 48)
            else:
                self._pulse(out, 2, 44 if sign < 0 else 45)
            return
        if self.library_stage == LIB_DECKPICK:
            if axis == 1:
                self.library_deck = 1 if sign < 0 else 2
            else:
                self.library_deck = 2 if self.library_deck == 1 else 1

    def update(self, pad: Pad, dt_ms: int = 20) -> list[dict]:
        out: list[dict] = []
        if dt_ms < 1:
            dt_ms = 1
        rate = dt_ms / 20.0
        step = self.relative_step * 127.0 * rate

        if pad.lb and pad.rb:
            self.bumper_chord = True
        if (not pad.lb) and self.lb_held:
            if (not self.lb_used) and (not self.bumper_chord):
                if self._library_on():
                    self.active_deck = 1
                    self.library_deck = 1
                elif not pad.rb:
                    node = NODES[self.focus]
                    if node["deck"] == 2 and node["mirror"]:
                        self._set_focus(node["mirror"])
                    elif node["deck"] == 0:
                        self._set_focus("D1_VOL")
            self.lb_used = False
        self.lb_held = bool(pad.lb)
        if (not pad.rb) and self.rb_held:
            if (not self.rb_used) and (not self.bumper_chord):
                if self._library_on():
                    self.active_deck = 2
                    self.library_deck = 2
                elif not pad.lb:
                    node = NODES[self.focus]
                    if node["deck"] == 1 and node["mirror"]:
                        self._set_focus(node["mirror"])
                    elif node["deck"] == 0:
                        self._set_focus("D2_VOL")
            self.rb_used = False
        self.rb_held = bool(pad.rb)
        if (not pad.lb) and (not pad.rb):
            self.bumper_chord = False

        # Library Mode gates X off unless a bumper override is active.
        ovr = 1 if pad.lb and not pad.rb else 2 if pad.rb and not pad.lb else 0
        vol_swap_gate = bool(pad.lb and pad.rb and not self._library_on())
        self.vol_swap_active = vol_swap_gate
        if pad.x and not self.prev["x"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self.x_held = True
                self.x_used_for_loop = False
                self.x_deck = ovr
            elif not self._library_on():
                self.x_held = True
                self.x_used_for_loop = False
                self.x_deck = self.active_deck
        elif (not pad.x) and self.x_held:
            self.x_held = False
            if (not self.x_used_for_loop) and not (self._library_on() and ovr == 0):
                self._pulse(out, self.x_deck - 1, 44, x_load=True)
            self.loop_sign = 0
            self.loop_timer_ms = 0
            self._reset_nav()
        self.prev["x"] = bool(pad.x)

        # Exactly one bumper, outside Library Mode and not holding X, freezes
        # navigation so a stick can scratch that deck. X loop sizing takes
        # priority and ends scratch. Both bumpers never scratch. Library browses.
        scratch_gate = ovr != 0 and not self._library_on() and not self.x_held
        if scratch_gate:
            self._reset_nav()
            self.loop_sign = 0
            self.loop_timer_ms = 0
            self._apply_circular_scratch(pad, ovr, out)
        else:
            self._end_scratch(out)

        if scratch_gate:
            pass
        elif vol_swap_gate:
            # Dual-volume lever swap freezes Left Stick navigation and X-loop sizing.
            self._reset_nav()
            self.loop_sign = 0
            self.loop_timer_ms = 0
        elif self.x_held and not (self._library_on() and ovr == 0):
            if pad.lefty < -self.nav_threshold:
                sign = -1
            elif pad.lefty > self.nav_threshold:
                sign = 1
            else:
                sign = 0
            if sign == 0:
                self.loop_sign = 0
                self.loop_timer_ms = 0
            elif sign != self.loop_sign:
                self._emit_loop_size(out, sign)
                self.loop_sign = sign
                self.loop_timer_ms = self.nav_initial_delay_ms
            else:
                self.loop_timer_ms -= dt_ms
                guard = 0
                while self.loop_timer_ms <= 0 and guard < 64:
                    self._emit_loop_size(out, self.loop_sign)
                    self.loop_timer_ms += self.nav_repeat_ms
                    guard += 1
        elif self._library_on():
            axis, sign = self._stick_axis(pad)
            if axis == 0:
                self._reset_nav()
            elif (not self.nav_active) or axis != self.nav_axis or sign != self.nav_sign:
                self._emit_library_step(out, axis, sign)
                self.nav_active = True
                self.nav_axis = axis
                self.nav_sign = sign
                self.nav_timer_ms = self.nav_initial_delay_ms
            else:
                self.nav_timer_ms -= dt_ms
                guard = 0
                while self.nav_timer_ms <= 0 and guard < 64:
                    self._emit_library_step(out, self.nav_axis, self.nav_sign)
                    self.nav_timer_ms += self.nav_repeat_ms
                    guard += 1
        else:
            axis, sign = self._stick_axis(pad)
            if axis == 0:
                self._reset_nav()
            elif (not self.nav_active) or axis != self.nav_axis or sign != self.nav_sign:
                self._move_nav(axis, sign)
                self.nav_active = True
                self.nav_axis = axis
                self.nav_sign = sign
                self.nav_timer_ms = self.nav_initial_delay_ms
            else:
                self.nav_timer_ms -= dt_ms
                guard = 0
                while self.nav_timer_ms <= 0 and guard < 64:
                    self._move_nav(self.nav_axis, self.nav_sign)
                    self.nav_timer_ms += self.nav_repeat_ms
                    guard += 1

        node = NODES[self.focus]
        if vol_swap_gate:
            delta_d1 = 0.0
            delta_d2 = 0.0
            if abs(pad.rightx) >= abs(pad.righty):
                d = self._shape_stick(float(pad.rightx))
                delta_d2 = d * step * VOL_SWAP_MULT
                delta_d1 = -delta_d2
            else:
                d = self._shape_stick(-float(pad.righty))
                delta_d1 = (d if self.active_deck == 1 else -d) * step * VOL_SWAP_MULT
                delta_d2 = -delta_d1
            if delta_d1 != 0.0 or delta_d2 != 0.0:
                k1 = self.knobs[(0, 7)]
                k2 = self.knobs[(1, 7)]
                k1["value"] = min(127.0, max(0.0, k1["value"] + delta_d1))
                k2["value"] = min(127.0, max(0.0, k2["value"] + delta_d2))
                self._emit_cc(out, 0, 7, int(round(k1["value"])), k1)
                self._emit_cc(out, 1, 7, int(round(k2["value"])), k2)
        elif (not scratch_gate) and (not self._library_on()) and node["knob"]:
            if self.focus in ("D1_RATE", "D2_RATE"):
                ch = node["ch"]
                shaped = self._shape_stick(-float(pad.righty))
                if shaped == 0.0:
                    self.rate_accum[ch] = 0.0
                else:
                    self.rate_accum[ch] += shaped * step
                    delta = int(math.trunc(self.rate_accum[ch]))
                    if delta != 0:
                        self.rate_accum[ch] -= float(delta)
                        delta = max(-63, min(63, delta))
                        # Relative tempo/rate encoder: unconditionally emit every non-zero tick.
                        out.append({"type": "cc", "ch": ch, "data1": 10, "data2": 64 + delta})
                        k = self.knobs[(ch, 10)]
                        k["value"] = min(127.0, max(0.0, k["value"] + float(delta)))
                        k["sent"] = int(round(k["value"]))
            else:
                if node["horizontal"]:
                    d = float(pad.rightx) if abs(pad.rightx) >= self.deadzone else -float(pad.righty)
                else:
                    d = -float(pad.righty)
                shaped = self._shape_stick(d)
                if shaped != 0.0:
                    slot = self.knobs[(node["ch"], node["cc"])]
                    slot["value"] = min(127.0, max(0.0, slot["value"] + shaped * step))
                    self._emit_cc(out, node["ch"], node["cc"], int(round(slot["value"])), slot)

        if pad.a and not self.prev["a"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_a, True, ovr - 1, 37, out)
            elif self._library_on():
                if self.library_stage == LIB_SIDEBAR:
                    self._pulse(out, 2, 50)
                    self.library_stage = LIB_TRACKS
                    self._reset_nav()
                    self.last_event = "LIBRARY TRACKS"
                elif self.library_stage == LIB_TRACKS:
                    self.library_stage = LIB_DECKPICK
                    self.library_deck = self.active_deck
                    self._reset_nav()
                    self.last_event = "PICK DECK"
                elif self.library_stage == LIB_DECKPICK:
                    self.active_deck = self.library_deck
                    self._pulse(out, self.library_deck - 1, 44, x_load=False)
                    self.last_event = "LOAD D2" if self.library_deck == 2 else "LOAD D1"
                    self.library_stage = LIB_OFF
                    self._reset_nav()
            elif self.x_held:
                self._drop_cut(out, True)
            elif node["knob"]:
                self.hold_a = {"held": False, "ch": -1, "note": 0}
            else:
                self._update_hold(self.hold_a, True, node["ch"], node["note"], out)
        elif (not pad.a) and self.prev["a"]:
            self._update_hold(self.hold_a, False, 0, 0, out)
        self.prev["a"] = bool(pad.a)

        # A swallowed B stays swallowed for the whole hold, or the next frame
        # would start a beatloop. Library B steps back one stage and never
        # emits note 46. Override beatloop still wins over Library Mode.
        if not pad.b:
            if self.hold_b["held"]:
                self._update_hold(self.hold_b, False, 0, 0, out)
            self.b_swallowed = False
        elif (not self.b_swallowed) and (not self.hold_b["held"]):
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_b, True, ovr - 1, 46, out)
            elif self._library_on():
                if self.library_stage == LIB_DECKPICK:
                    self.library_stage = LIB_TRACKS
                    self._pulse(out, 2, 48)
                    self._reset_nav()
                    self.last_event = "LIBRARY TRACKS"
                elif self.library_stage == LIB_TRACKS:
                    self.library_stage = LIB_SIDEBAR
                    self._pulse(out, 2, 49)
                    self._reset_nav()
                    self.last_event = "LIBRARY SIDEBAR"
                else:
                    self.library_stage = LIB_OFF
                    self._reset_nav()
                self.b_swallowed = True
            elif self.x_held:
                self._drop_cut(out, False)
                self.b_swallowed = True
            else:
                self._update_hold(self.hold_b, True, self.active_deck - 1, 46, out)

        if not pad.y:
            if self.hold_y["held"]:
                self._update_hold(self.hold_y, False, 0, 0, out)
            self.y_swallowed = False
        elif (not self.y_swallowed) and (not self.hold_y["held"]):
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_y, True, ovr - 1, 38, out)
            elif self._library_on():
                self.y_swallowed = True
            else:
                self._update_hold(self.hold_y, True, self.active_deck - 1, 38, out)
                self._set_focus("D2_SYNC" if self.active_deck == 2 else "D1_SYNC")
        self.prev["y"] = bool(pad.y)

        if pad.dpad_left and not self.prev["dpad_left"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._pulse(out, ovr - 1, 43)
            elif self.library_stage == LIB_DECKPICK:
                self.library_deck = 1
            else:
                self._set_focus("D2_VOL" if self.active_deck == 2 else "D1_VOL")
        if pad.dpad_right and not self.prev["dpad_right"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._pulse(out, ovr - 1, 36)
            elif self.library_stage == LIB_DECKPICK:
                self.library_deck = 2
            else:
                self._set_focus("D2_PLAY" if self.active_deck == 2 else "D1_PLAY")
        if pad.l3 and not self.prev["l3"]:
            # Rising-edge L3 jumps to Hotcue 1. It does not scratch.
            if ovr != 0:
                self._mark_override_used(ovr)
            elif not self._library_on():
                self._set_focus("D2_HC1" if self.active_deck == 2 else "D1_HC1")
        if self.hold_back["held"]:
            if not pad.back:
                self._update_hold(self.hold_back, False, 0, 0, out)
        elif pad.back and not self.prev["back"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_back, True, ovr - 1, 41, out)
            else:
                self._set_focus("D2_FILTER" if self.active_deck == 2 else "D1_FILTER")
        self.prev["dpad_left"] = bool(pad.dpad_left)
        self.prev["dpad_right"] = bool(pad.dpad_right)
        self.prev["l3"] = bool(pad.l3)
        self.prev["back"] = bool(pad.back)

        if self.hold_hc_up["held"]:
            if not pad.dpad_up:
                self._update_hold(self.hold_hc_up, False, 0, 0, out)
        elif pad.dpad_up and not self.prev["dpad_up"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_hc_up, True, ovr - 1, 39, out)
            elif self.library_stage == LIB_DECKPICK:
                self.library_deck = 2 if self.library_deck == 1 else 1
            else:
                self._pulse(out, 2, 44)
        self.prev["dpad_up"] = bool(pad.dpad_up)

        if self.hold_hc_down["held"]:
            if not pad.dpad_down:
                self._update_hold(self.hold_hc_down, False, 0, 0, out)
        elif pad.dpad_down and not self.prev["dpad_down"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_hc_down, True, ovr - 1, 40, out)
            elif self.library_stage == LIB_DECKPICK:
                self.library_deck = 2 if self.library_deck == 1 else 1
            else:
                self._pulse(out, 2, 45)
        self.prev["dpad_down"] = bool(pad.dpad_down)

        if self.hold_start["held"]:
            if not pad.start:
                self._update_hold(self.hold_start, False, 0, 0, out)
        elif pad.start and not self.prev["start"]:
            if ovr != 0:
                self._mark_override_used(ovr)
                self._update_hold(self.hold_start, True, ovr - 1, 42, out)
            elif self._library_on():
                self.library_stage = LIB_OFF
                self._reset_nav()
                self.last_event = "LIBRARY D2" if self.active_deck == 2 else "LIBRARY D1"
            else:
                self._enter_library(out)
        self.prev["start"] = bool(pad.start)

        if pad.r3 and not self.prev["r3"]:
            if pad.lb and pad.rb:
                self.bumper_chord = True
                self._end_scratch(out)
                ch = self.active_deck - 1
                for cc, default in DECK_RESET_CC.items():
                    slot = self.knobs[(ch, cc)]
                    slot["value"] = float(default)
                    slot["sent"] = int(default)
                    out.append({"type": "cc", "ch": ch, "data1": cc, "data2": int(default)})
                self._pulse(out, ch, 65)
                self.last_event = "RESET D2" if self.active_deck == 2 else "RESET D1"
            elif ovr != 0:
                # A single bumper consumes R3. LB+RB+R3 is the only chord, and it never scratches.
                self._mark_override_used(ovr)
            elif not self._library_on():
                cur = NODES[self.focus]
                hc = self._hotcue_index(cur["name"])
                if cur["knob"]:
                    if self.focus in ("D1_RATE", "D2_RATE"):
                        self.rate_accum[cur["ch"]] = 0.0
                    slot = self.knobs[(cur["ch"], cur["cc"])]
                    slot["value"] = float(cur["default"])
                    slot["sent"] = int(cur["default"])
                    out.append({"type": "cc", "ch": cur["ch"], "data1": cur["cc"], "data2": int(cur["default"])})
                elif hc is not None:
                    # HC1..4 -> 51..54. HC5..8 -> 61..64.
                    note = (51 + hc) if hc < 4 else (57 + hc)
                    out.append({"type": "note_on", "ch": cur["ch"], "data1": note, "data2": 127})
                    out.append({"type": "note_off", "ch": cur["ch"], "data1": note, "data2": 0})
                    self.last_event = f"CLR HC{hc + 1}"
        self.prev["r3"] = bool(pad.r3)

        slot = self.knobs[(2, 8)]
        lt = self._shape_trigger(float(pad.lt))
        rt = self._shape_trigger(float(pad.rt))
        if lt != 0.0 or rt != 0.0:
            slot["value"] = min(127.0, max(0.0, slot["value"] + (rt - lt) * step))
            self._emit_cc(out, 2, 8, int(round(slot["value"])), slot)
        return out


def _edge(pad: Pad, **changes) -> Pad:
    nxt = pad.clone()
    for key, value in changes.items():
        setattr(nxt, key, value)
    return nxt


def _play(frames: list[Pad], dt_ms: int = 20) -> tuple[SpecMapper, list[dict], list[tuple[bool, bool, list[dict]]]]:
    mapper = SpecMapper()
    events: list[dict] = []
    xframes: list[tuple[bool, bool, list[dict]]] = []
    prev_x = False
    for pad in frames:
        ev = mapper.update(pad, dt_ms)
        events.extend(ev)
        xframes.append((prev_x, bool(pad.x), ev))
        prev_x = bool(pad.x)
    return mapper, events, xframes


def _neutral() -> Pad:
    return Pad()


def motif_rapid_cue_hotcue() -> list[Pad]:
    """Rapid A press/release on Cue and Hc1..Hc8, plus a mid-hold mirror jump."""
    frames: list[Pad] = []
    cur = _neutral()
    # L3 -> Hc1, then walk left/up to Cue.
    frames.append(_edge(cur, l3=True))
    frames.append(_neutral())
    # Hc1 left = Start, left = Play, up = Cue.
    for lx, ly in ((-1.0, 0.0), (-1.0, 0.0), (0.0, -1.0)):
        frames.append(_edge(_neutral(), leftx=lx, lefty=ly))
        frames.append(_neutral())
    for _ in range(12):
        frames.append(_edge(_neutral(), a=True))
        frames.append(_neutral())
    # Hold A, mirror-jump with RB, then release A. NoteOff stays on deck 1.
    frames.append(_edge(_neutral(), a=True))
    held = _edge(_neutral(), a=True, rb=True)
    frames.append(held)
    frames.append(_edge(_neutral(), a=True))  # RB release while A held
    frames.append(_neutral())
    # Back to deck-1 hotcues via L3 after the mirror landed on deck 2.
    # Force deck 1: dpad right is Play of the active deck; use LB tap later.
    # Land on D2_CUE after the mirror. LB tap returns to D1_CUE.
    frames.append(_edge(_neutral(), lb=True))
    frames.append(_neutral())
    frames.append(_edge(_neutral(), l3=True))
    frames.append(_neutral())
    for hop in range(4):
        for _ in range(8):
            frames.append(_edge(_neutral(), a=True))
            frames.append(_neutral())
        if hop < 3:
            frames.append(_edge(_neutral(), leftx=1.0))
            frames.append(_neutral())
    # HC4 down into the second row, then left across Hc8..Hc5 (notes 60..57).
    frames.append(_edge(_neutral(), lefty=1.0))
    frames.append(_neutral())
    for hop in range(4):
        for _ in range(4):
            frames.append(_edge(_neutral(), a=True))
            frames.append(_neutral())
        if hop < 3:
            frames.append(_edge(_neutral(), leftx=-1.0))
            frames.append(_neutral())
    return frames


def motif_ultimate_reset() -> list[Pad]:
    """Raise Gain and Rate, lower Volume, then LB+RB+R3. Gain & Rate stay; syncOff pulses."""
    frames = []
    frames.append(_edge(_neutral(), dpad_left=True))  # M1 -> Volume
    frames.append(_neutral())
    frames.append(_edge(_neutral(), lefty=-1.0))  # Vol up -> Gain
    frames.append(_neutral())
    for _ in range(6):
        frames.append(_edge(_neutral(), righty=-1.0))  # stick up raises Gain off 64
    frames.append(_neutral())
    frames.append(_edge(_neutral(), leftx=-1.0))  # Gain left -> EqHigh
    frames.append(_neutral())
    frames.append(_edge(_neutral(), lefty=1.0))  # EqHigh down -> EqMid
    frames.append(_neutral())
    frames.append(_edge(_neutral(), leftx=-1.0))  # EqMid left -> Rate
    frames.append(_neutral())
    for _ in range(6):
        frames.append(_edge(_neutral(), righty=-1.0))  # stick up raises Rate off 64
    frames.append(_neutral())
    frames.append(_edge(_neutral(), leftx=1.0))  # Rate right -> EqMid
    frames.append(_neutral())
    frames.append(_edge(_neutral(), lefty=-1.0))  # EqMid up -> EqHigh
    frames.append(_neutral())
    frames.append(_edge(_neutral(), leftx=1.0))  # EqHigh right -> Gain
    frames.append(_neutral())
    frames.append(_edge(_neutral(), lefty=1.0))  # Gain down -> Volume
    frames.append(_neutral())
    for _ in range(8):
        frames.append(_edge(_neutral(), righty=1.0))  # stick down lowers Volume
    # A library pulse is not a deck CC. It splits the setup CCs from the reset burst.
    frames.append(_edge(_neutral(), dpad_up=True))
    frames.append(_neutral())
    frames.append(_edge(_neutral(), lb=True, rb=True))
    frames.append(_edge(_neutral(), lb=True, rb=True, r3=True))
    frames.append(_edge(_neutral(), lb=True, rb=True, r3=True))  # held: no second burst
    frames.append(_edge(_neutral(), lb=True, rb=True))
    frames.append(_edge(_neutral(), lb=True))  # RB release must not mirror to Vol D2
    frames.append(_neutral())  # LB release suppressed as well
    return frames


def motif_m1_volume() -> list[Pad]:
    """M1 / D-pad Left jumps to the active deck's Volume node, both decks."""
    frames = []
    frames.append(_edge(_neutral(), dpad_left=True))
    frames.append(_neutral())
    # RB tap on Vol D1 mirrors to Vol D2.
    frames.append(_edge(_neutral(), rb=True))
    frames.append(_neutral())
    # Step off Volume so the next M1 edge is observable.
    frames.append(_edge(_neutral(), leftx=1.0))
    frames.append(_neutral())
    frames.append(_edge(_neutral(), dpad_left=True))
    frames.append(_neutral())
    return frames


def motif_hotcue_clear() -> list[Pad]:
    """R3 on Hc1..Hc8 of both decks emits notes 51..54 and 61..64."""
    frames = []
    frames.append(_edge(_neutral(), l3=True))
    frames.append(_neutral())
    for hop in range(4):
        frames.append(_edge(_neutral(), r3=True))
        frames.append(_neutral())
        if hop < 3:
            frames.append(_edge(_neutral(), leftx=1.0))
            frames.append(_neutral())
    # HC4 down to HC8, then left across HC7..HC5.
    frames.append(_edge(_neutral(), lefty=1.0))
    frames.append(_neutral())
    for hop in range(4):
        frames.append(_edge(_neutral(), r3=True))
        frames.append(_neutral())
        if hop < 3:
            frames.append(_edge(_neutral(), leftx=-1.0))
            frames.append(_neutral())
    # D1_HC5 mirrors to D2_HC5. Sticks stay centered so this tap does not scratch.
    frames.append(_edge(_neutral(), rb=True))
    frames.append(_neutral())
    for hop in range(4):
        frames.append(_edge(_neutral(), r3=True))
        frames.append(_neutral())
        if hop < 3:
            frames.append(_edge(_neutral(), leftx=1.0))
            frames.append(_neutral())
    # D2_HC8 up to D2_HC4, then left across HC3..HC1.
    frames.append(_edge(_neutral(), lefty=-1.0))
    frames.append(_neutral())
    for hop in range(4):
        frames.append(_edge(_neutral(), r3=True))
        frames.append(_neutral())
        if hop < 3:
            frames.append(_edge(_neutral(), leftx=-1.0))
            frames.append(_neutral())
    return frames


def motif_bumper_scratch() -> list[Pad]:
    """RB plus a circular right stick scratches deck 2. L3 then jumps to Hc1."""
    frames = []
    radius = 0.8
    step = 0.3
    frames.append(_edge(_neutral(), rb=True, rightx=radius, righty=0.0))
    theta = -step  # CCW: dtheta < 0, forward, CC 11 > 64
    frames.append(_edge(
        _neutral(), rb=True,
        rightx=radius * math.cos(theta), righty=radius * math.sin(theta),
    ))
    theta = 0.0  # CW back to the start, rewind, CC 11 < 64
    frames.append(_edge(
        _neutral(), rb=True,
        rightx=radius * math.cos(theta), righty=radius * math.sin(theta),
    ))
    frames.append(_neutral())  # bumper release: NoteOff 56, no mirror
    frames.append(_edge(_neutral(), l3=True))  # rising edge jumps to Hc1, no scratch
    frames.append(_neutral())
    frames.append(_edge(_neutral(), r3=True))  # rising edge clears Hc1, no scratch
    frames.append(_neutral())
    return frames


def motif_x_hold_loop() -> list[Pad]:
    """X + left stick resizes the loop. Release must not emit Track Load note 44."""
    frames = []
    held = _edge(_neutral(), x=True)
    frames.append(held)
    frames.append(held)
    frames.append(_edge(held, lefty=-1.0))  # double
    frames.append(_edge(held, lefty=1.0))   # halve
    frames.append(_edge(held, leftx=1.0, lefty=0.0))  # horizontal: no nav, no load
    frames.append(_neutral())  # release
    # Deck 2: RB tap from Crossfader goes to Vol D2, then the same gesture.
    frames.append(_edge(_neutral(), rb=True))
    frames.append(_neutral())
    held2 = _edge(_neutral(), x=True)
    frames.append(held2)
    frames.append(_edge(held2, lefty=-1.0))
    frames.append(_neutral())
    return frames


def motif_library_flow() -> list[Pad]:
    """Start opens Tracks, then Sidebar, DeckPick, and an A load. B never beatloops."""
    frames: list[Pad] = []

    def tap(**kwargs):
        frames.append(_edge(_neutral(), **kwargs))
        frames.append(_neutral())

    tap(start=True)             # Tracks, ch2 note 48, library_deck = active deck
    tap(righty=-1.0)            # knobs frozen
    tap(lefty=-1.0)             # tracks up, note 44
    tap(lefty=1.0)              # tracks down, note 45
    tap(leftx=1.0)              # tracks right refocuses tracks, note 48
    tap(leftx=-1.0)             # tracks left opens Sidebar, note 49
    tap(lefty=-1.0)
    tap(lefty=1.0)
    tap(leftx=-1.0)             # sidebar collapse, note 51
    tap(leftx=1.0)              # sidebar expand, note 52
    tap(a=True)                 # libraryEnter note 50, back to Tracks, no Load
    tap(a=True)                 # DeckPick, no Load
    tap(leftx=1.0)              # pick deck 2, no MIDI
    tap(b=True)                 # back to Tracks, note 48, no Load, no beatloop
    tap(a=True)                 # DeckPick again
    tap(leftx=-1.0)             # pick deck 1, no MIDI
    tap(dpad_up=True)           # toggle to deck 2
    tap(dpad_down=True)         # toggle to deck 1
    tap(dpad_right=True)        # M2 picks deck 2, focus stays
    tap(dpad_left=True)         # M1 picks deck 1, focus stays
    tap(lb=True)                # release selects deck 1
    tap(rb=True)                # release selects deck 2 and active deck
    tap(b=True)                 # Tracks
    tap(a=True)                 # DeckPick copies active deck 2
    tap(a=True)                 # Load D2 note 44 ch1, library exits
    tap(start=True)             # re-enter Tracks on deck 2
    tap(x=True)                 # X inside Library Mode does not Track-Load
    tap(b=True)                 # Sidebar
    tap(b=True)                 # Sidebar B exits, no beatloop
    tap(start=True)
    tap(y=True)                 # Y is swallowed
    tap(start=True)             # Start exits with no focus-tracks note
    return frames


def motif_vol_swap() -> list[Pad]:
    """LB+RB+RightStick moves D1 and D2 Volume CCs rapidly in opposite directions."""
    frames = []
    # Start on D1_PLAY so a stray left-stick nav or bumper release mirror would be visible.
    frames.append(_edge(_neutral(), dpad_right=True))
    frames.append(_neutral())
    # Hold LB+RB and tilt right stick left (-X) while pushing left stick right:
    # D1 Vol rises, D2 Vol drops, focus stays D1_PLAY, no scratch note 56.
    for _ in range(3):
        frames.append(_edge(_neutral(), lb=True, rb=True, rightx=-1.0, leftx=1.0))
    # Reverse right stick right (+X): D1 Vol drops, D2 Vol rises.
    for _ in range(3):
        frames.append(_edge(_neutral(), lb=True, rb=True, rightx=1.0))
    # Release RB then LB: bumper_chord suppresses mirror jump.
    frames.append(_edge(_neutral(), lb=True))
    frames.append(_neutral())
    return frames


def motif_drop_cut() -> list[Pad]:
    """All four v3.7 X+B / X+A drop-cut combos across Deck 1 and Deck 2."""
    frames = []
    # Move focus to D1_PLAY so focus mirroring across decks is observable.
    frames.append(_edge(_neutral(), dpad_right=True))
    frames.append(_neutral())
    # Nudge crossfader off center so CC 8 -> 64 is definitely emitted.
    frames.append(_edge(_neutral(), rt=1.0))
    frames.append(_neutral())
    # 1) D1 -> X+B -> Play D2 (ch1 note 66)
    frames.append(_edge(_neutral(), x=True))
    frames.append(_edge(_neutral(), x=True, b=True))
    frames.append(_edge(_neutral(), x=True))
    frames.append(_neutral())
    # 2) D2 -> X+A -> HC1+Play D1 (ch0 note 67)
    frames.append(_edge(_neutral(), rt=1.0))
    frames.append(_neutral())
    frames.append(_edge(_neutral(), x=True))
    frames.append(_edge(_neutral(), x=True, a=True))
    frames.append(_edge(_neutral(), x=True))
    frames.append(_neutral())
    # 3) D1 -> X+A -> HC1+Play D2 (ch1 note 67)
    frames.append(_edge(_neutral(), lt=1.0))
    frames.append(_neutral())
    frames.append(_edge(_neutral(), x=True))
    frames.append(_edge(_neutral(), x=True, a=True))
    frames.append(_edge(_neutral(), x=True))
    frames.append(_neutral())
    # 4) D2 -> X+B -> Play D1 (ch0 note 66)
    frames.append(_edge(_neutral(), rt=1.0))
    frames.append(_neutral())
    frames.append(_edge(_neutral(), x=True))
    frames.append(_edge(_neutral(), x=True, b=True))
    frames.append(_edge(_neutral(), x=True))
    frames.append(_neutral())
    return frames


def motif_relative_rate() -> list[Pad]:
    """Relative CC 10 tempo/rate nudges (non-dedup ticks != 64) and R3 reset to 64 on both decks."""
    frames = []
    # Walk CROSSFADER -> D1_VOL -> D1_GAIN -> D1_EQ_HIGH -> D1_EQ_MID -> D1_RATE.
    frames.append(_edge(_neutral(), dpad_left=True))
    frames.append(_neutral())
    for lx, ly in ((0.0, -1.0), (-1.0, 0.0), (0.0, 1.0), (-1.0, 0.0)):
        frames.append(_edge(_neutral(), leftx=lx, lefty=ly))
        frames.append(_neutral())
    # Push up on D1_RATE (6 frames -> repeated >64 ticks with duplicates, no 64).
    for _ in range(6):
        frames.append(_edge(_neutral(), righty=-1.0))
    frames.append(_neutral())  # clears rate_accum[0]
    frames.append(_edge(_neutral(), r3=True))  # explicit CC 10 = 64 reset on ch0
    frames.append(_neutral())
    # Mirror to D2_RATE via RB tap, then push down (6 frames -> repeated <64 ticks).
    frames.append(_edge(_neutral(), rb=True))
    frames.append(_neutral())
    for _ in range(6):
        frames.append(_edge(_neutral(), righty=1.0))
    frames.append(_neutral())  # clears rate_accum[1]
    frames.append(_edge(_neutral(), r3=True))  # explicit CC 10 = 64 reset on ch1
    frames.append(_neutral())
    return frames


def scenario_from_pads(name: str, frames: list[Pad], delay_ms: int = 20) -> dict:
    steps = []
    for pad in frames:
        buttons = {
            "a": int(pad.a), "b": int(pad.b), "x": int(pad.x), "y": int(pad.y),
            "lb": int(pad.lb), "rb": int(pad.rb), "back": int(pad.back), "start": int(pad.start),
            "l3": int(pad.l3), "r3": int(pad.r3),
            "dpad_up": int(pad.dpad_up), "dpad_down": int(pad.dpad_down),
            "dpad_left": int(pad.dpad_left), "dpad_right": int(pad.dpad_right),
            "m1": 0, "m2": 0, "guide": 0,
        }
        axes = {
            "lx": pad.leftx, "ly": pad.lefty, "rx": pad.rightx, "ry": pad.righty,
            "lt": pad.lt, "rt": pad.rt,
        }
        steps.append({
            "delay_ms": delay_ms,
            "cmd": "set",
            "args": {"buttons": buttons, "axes": axes},
            "expected_notes": [],
        })
    return {"name": name, "source": "x15-loop-oracle", "steps": steps}


def pads_from_scenario(steps: list[dict], remap: Optional[dict] = None) -> list[Pad]:
    """Fold scenario steps into pad frames. `press` becomes down then up."""
    remap = dict(remap or {"m1": "dpad_left", "m2": "dpad_right"})
    cur = _neutral()
    frames: list[Pad] = []
    for step in steps:
        cmd = step.get("cmd")
        args = step.get("args") or {}
        if cmd == "reset":
            cur = _neutral()
            frames.append(cur.clone())
            continue
        if cmd == "remap":
            if "m1" in step or "m1" in args:
                remap["m1"] = step.get("m1", args.get("m1"))
            if "m2" in step or "m2" in args:
                remap["m2"] = step.get("m2", args.get("m2"))
            continue
        if cmd not in ("set", "press"):
            continue
        if cmd == "set":
            buttons = args.get("buttons") or step.get("buttons") or {}
            axes = args.get("axes") or step.get("axes") or {}
            for name, value in buttons.items():
                if hasattr(cur, name):
                    setattr(cur, name, bool(value))
            for src, value in axes.items():
                dest = {"lx": "leftx", "ly": "lefty", "rx": "rightx", "ry": "righty"}.get(src, src)
                if hasattr(cur, dest):
                    setattr(cur, dest, float(value))
            _apply_paddle(cur, buttons, remap)
            frames.append(cur.clone())
        else:
            button = step.get("button", args.get("button"))
            if not button:
                continue
            down = cur.clone()
            if hasattr(down, button):
                setattr(down, button, True)
            _apply_paddle(down, {button: 1}, remap)
            frames.append(down)
            up = cur.clone()
            frames.append(up)
    return frames


def _apply_paddle(pad: Pad, buttons: dict, remap: dict) -> None:
    for paddle in ("m1", "m2"):
        if buttons.get(paddle):
            target = remap.get(paddle)
            if target and hasattr(pad, target):
                setattr(pad, target, True)


def run_spec_invariants() -> list[OracleResult]:
    """DJ invariants scored on the v3.8 motif sequences."""
    started = time.perf_counter()
    results = []

    mapper, events, _x = _play(motif_rapid_cue_hotcue())
    issues = stuck_note_issues(events, notes=HOLDABLE_NOTES, channels=(0, 1))
    issues += stuck_note_issues(events)
    # Mid-hold mirror of Cue must NoteOff on channel 0.
    cue_off_d2 = sum(1 for e in events if e["type"] == "note_off" and e["ch"] == 1 and e["data1"] == 37)
    if cue_off_d2:
        issues.append(f"Cue NoteOff leaked onto deck 2 ({cue_off_d2})")
    results.append(_result(
        "invariant: no stuck NoteOn on rapid A/HC/Cue release",
        "fail" if issues else "pass",
        "holdable notes 37/39-42/57-60 closed; NoteOff stayed on the pressed channel"
        if not issues else "; ".join(issues[:8]),
        "Pair every Cue/Hotcue NoteOn (37, 39-42, 57-60) with a NoteOff on the channel "
        "that was pressed, including when LB/RB mirrors the cursor before release.",
        None if not issues else scenario_from_pads("repro-stuck-noteon", motif_rapid_cue_hotcue()),
        {"events": len(events), "focus": mapper.focus},
        started,
    ))

    started = time.perf_counter()
    mapper, events, _x = _play(motif_ultimate_reset())
    bursts = find_ultimate_resets(events)
    problems = []
    gain = mapper.knob_value(0, 1)
    rate = mapper.knob_value(0, 10)
    sync_off_ons = sum(
        1 for e in events if e["type"] == "note_on" and e["ch"] == 0 and e["data1"] == 65
    )
    sync_off_offs = sum(
        1 for e in events if e["type"] == "note_off" and e["ch"] == 0 and e["data1"] == 65
    )
    if not bursts:
        problems.append(
            "LB+RB+R3 did not force the 5 deck CCs (Volume 100 / syncOff 65 missing, "
            "or Gain CC 1 / Rate CC 10 was emitted)"
        )
    else:
        if not any(
            b["channel"] == 0
            and b["values"].get(7) == 100
            and 1 not in b["values"]
            and 10 not in b["values"]
            and b.get("sync_off") is True
            for b in bursts
        ):
            problems.append(
                f"Volume CC 7 was not forced to 100 with syncOff 65 and no Gain/Rate (bursts={bursts})"
            )
    if sync_off_ons != 1 or sync_off_offs != 1:
        problems.append(f"expected one ch0 note 65 syncOff pulse, saw on={sync_off_ons} off={sync_off_offs}")
    if mapper.focus != "D1_VOL":
        problems.append(f"mirror jump was not suppressed, focus={mapper.focus}")
    if mapper.active_deck != 1:
        problems.append(f"active deck changed to {mapper.active_deck}")
    if gain == 64 or rate == 64 or mapper.knob_value(0, 7) != 100 or any(
        mapper.knob_value(0, cc) != 64 for cc in (2, 3, 4, 5)
    ):
        problems.append(
            "latched knobs "
            + " ".join(f"{cc}={mapper.knob_value(0, cc)}" for cc in (1, 2, 3, 4, 5, 7, 10))
        )
    # Held R3 must not emit a second 5-CC burst.
    if len(bursts) != 1:
        problems.append(f"expected exactly one reset burst, saw {len(bursts)}")
    results.append(_result(
        "invariant: LB+RB+R3 resets 5 CCs, pulses syncOff 65, preserves Gain & Rate",
        "fail" if problems else "pass",
        f"one burst CC 2/3/4/5=64 and CC 7=100 + note 65 on deck 1; Gain={gain} Rate={rate} kept; focus stayed Vol D1"
        if not problems else "; ".join(problems),
        "On LB+RB+R3 rising edge, force-emit the five active-deck CCs (EQ/Filter 64, Volume 100), "
        "pulse note 65 (syncOff), and leave Gain (CC 1) & Rate (CC 10) unsent. "
        "Latch bumper_chord so neither bumper release mirror-jumps.",
        None if not problems else scenario_from_pads("repro-ultimate-reset", motif_ultimate_reset()),
        {"focus": mapper.focus, "bursts": bursts, "event": mapper.last_event},
        started,
    ))

    started = time.perf_counter()
    # Score the two M1 edges by replaying and sampling focus after each dpad_left rise.
    mapper = SpecMapper()
    focus_trace = []
    prev_left = False
    for pad in motif_m1_volume():
        mapper.update(pad, 20)
        if pad.dpad_left and not prev_left:
            focus_trace.append(mapper.focus)
        prev_left = bool(pad.dpad_left)
    problems = []
    if focus_trace != ["D1_VOL", "D2_VOL"]:
        problems.append(f"M1 focus trace {focus_trace}, expected ['D1_VOL', 'D2_VOL']")
    results.append(_result(
        "invariant: M1 -> Volume zone jump",
        "fail" if problems else "pass",
        "D-pad Left jumped to Vol D1 then, on deck 2, to Vol D2"
        if not problems else "; ".join(problems),
        "Map M1 to dpad_left. On that rising edge, move focus to D1_VOL or D2_VOL of the active deck.",
        None if not problems else scenario_from_pads("repro-m1-volume", motif_m1_volume()),
        {"focus_trace": focus_trace, "end_focus": mapper.focus, "deck": mapper.active_deck},
        started,
    ))

    started = time.perf_counter()
    mapper, events, _x = _play(motif_hotcue_clear())
    issues = hotcue_clear_issues(events, require_all=True)
    # Deck 1 clears then deck 2 clears: each note once per channel.
    for ch in (0, 1):
        for note in HOTCUE_CLEAR_NOTES:
            ons = sum(1 for e in events if e["type"] == "note_on" and e["ch"] == ch and e["data1"] == note)
            if ons != 1:
                issues.append(f"expected one clear pulse ch{ch} note {note}, saw {ons}")
    # R3 on Cue (not a hotcue) stays silent.
    silent = SpecMapper()
    cue_frames = []
    cue_frames.append(_edge(_neutral(), l3=True))
    cue_frames.append(_neutral())
    # Walk Hc1 -> Start -> Play -> Cue, then R3.
    for lx, ly in ((-1.0, 0.0), (-1.0, 0.0), (0.0, -1.0)):
        cue_frames.append(_edge(_neutral(), leftx=lx, lefty=ly))
        cue_frames.append(_neutral())
    cue_frames.append(_edge(_neutral(), r3=True))
    _m2, cue_events, _ = _play(cue_frames)
    if _m2.focus != "D1_CUE":
        issues.append(f"R3 silence setup focus={_m2.focus}, expected D1_CUE")
    if any(e["type"] != "cc" for e in cue_events):
        # Navigation emits no MIDI. Any note here is a false clear.
        notes = [e for e in cue_events if e["type"] != "cc"]
        if notes:
            issues.append(f"R3 on Cue emitted {notes[:4]}")
    results.append(_result(
        "invariant: R3 hotcue clear notes 51-54 and 61-64",
        "fail" if issues else "pass",
        "Hc1..Hc8 on both decks emitted paired notes 51-54 and 61-64; R3 on Cue was silent"
        if not issues else "; ".join(issues[:8]),
        "R3 on a focused Hc1..Hc4 emits notes 51..54. R3 on Hc5..Hc8 emits notes 61..64. "
        "R3 on any other button emits nothing. LB+RB+R3 stays on the 5-knob + syncOff reset path and preserves Gain & Rate.",
        None if not issues else scenario_from_pads("repro-hotcue-clear", motif_hotcue_clear()),
        {"last_event": mapper.last_event, "events": len(events)},
        started,
    ))

    started = time.perf_counter()
    mapper, events, xframes = _play(motif_x_hold_loop())
    issues = x_load_violations(xframes)
    doubles = sum(1 for e in events if e["type"] == "note_on" and e["data1"] == 48)
    halves = sum(1 for e in events if e["type"] == "note_on" and e["data1"] == 49)
    if doubles < 2:
        issues.append(f"expected loop-double note 48 on both decks, saw {doubles}")
    if halves < 1:
        issues.append(f"expected loop-halve note 49, saw {halves}")
    if mapper.focus != "D2_VOL":
        issues.append(f"X hold moved the cursor or deck-2 setup drifted, focus={mapper.focus}")
    results.append(_result(
        "invariant: X hold + LStick loop resize never fires Track Load note 44",
        "fail" if issues else "pass",
        "notes 48/49 fired; deck-channel note 44 did not fire on X release"
        if not issues else "; ".join(issues),
        "While X is held, left-stick up/down emits loop double (48) / halve (49) and sets "
        "x_used_for_loop. The X release must then skip Track Load note 44. The cursor stays put.",
        None if not issues else scenario_from_pads("repro-x-hold-load", motif_x_hold_loop()),
        {"focus": mapper.focus, "doubles": doubles, "halves": halves},
        started,
    ))

    started = time.perf_counter()
    mapper, events, _x = _play(motif_bumper_scratch())
    issues = stuck_note_issues(events, notes=(56,), channels=(0, 1))
    note_on = [e for e in events if e["type"] == "note_on" and e["data1"] == 56]
    note_off = [e for e in events if e["type"] == "note_off" and e["data1"] == 56]
    cc11 = [e for e in events if e["type"] == "cc" and e["data1"] == 11]
    if len(note_on) != 1 or note_on[0]["ch"] != 1:
        issues.append(f"expected one deck-2 scratch NoteOn 56, saw {note_on[:3]}")
    if len(note_off) != 1 or note_off[0]["ch"] != 1:
        issues.append(f"expected one deck-2 scratch NoteOff 56, saw {note_off[:3]}")
    if not any(e["ch"] == 1 and e["data2"] > 64 for e in cc11):
        issues.append(f"CCW scratch did not emit CC 11 > 64 ({[e['data2'] for e in cc11]})")
    if not any(e["ch"] == 1 and e["data2"] < 64 for e in cc11):
        issues.append(f"CW scratch did not emit CC 11 < 64 ({[e['data2'] for e in cc11]})")
    if mapper.focus != "D1_HC1":
        issues.append(f"L3 did not land on Hc1, focus={mapper.focus}")
    if mapper.scratch_deck != 0:
        issues.append(f"scratch still engaged on deck {mapper.scratch_deck}")
    clears = [e for e in events if e["type"] == "note_on" and e["data1"] == 51]
    if len(clears) != 1:
        issues.append(f"rising R3 on Hc1 should clear note 51 once, saw {len(clears)}")
    # Both bumpers plus a stick on the rim must not scratch. L3/R3 alone must not either.
    both, both_events, _b = _play([
        _edge(_neutral(), lb=True, rb=True, rightx=0.8, righty=0.0),
        _neutral(),
    ])
    if any(e["data1"] == 56 for e in both_events):
        issues.append("LB+RB engaged scratch note 56")
    if both.scratch_deck != 0:
        issues.append("LB+RB left scratch engaged")
    lone, lone_events, _l = _play([
        _edge(_neutral(), l3=True, rightx=0.8, righty=0.0),
        _neutral(),
        _edge(_neutral(), r3=True, rightx=0.8, righty=0.0),
        _neutral(),
    ])
    if any(e["data1"] == 56 for e in lone_events):
        issues.append("rising L3/R3 emitted scratch note 56")
    if lone.focus != "D1_HC1":
        issues.append(f"lone L3 focus={lone.focus}, expected D1_HC1")
    results.append(_result(
        "invariant: bumper scratch note 56 / CC 11; L3/R3 do not scratch",
        "fail" if issues else "pass",
        "RB + CCW NoteOn 56 and CC 11 > 64; CW CC 11 < 64; release NoteOff 56; L3 jumped to Hc1"
        if not issues else "; ".join(issues[:8]),
        "Hold exactly one of LB or RB and spin a stick past radius 0.45 to emit NoteOn 56. "
        "CCW rotation emits CC 11 above 64 (forward); CW emits CC 11 below 64 (rewind). "
        "Releasing the bumper emits NoteOff 56 and does not mirror. Rising-edge L3 jumps to "
        "Hotcue 1 and rising-edge R3 clears or resets. Neither click scratches, and LB+RB never does.",
        None if not issues else scenario_from_pads("repro-bumper-scratch", motif_bumper_scratch()),
        {"focus": mapper.focus, "cc11": [e["data2"] for e in cc11], "event": mapper.last_event},
        started,
    ))

    started = time.perf_counter()
    mapper = SpecMapper()
    issues = []
    focus0 = mapper.focus

    def _ons(ev: list[dict], ch: int, note: int) -> int:
        return sum(1 for e in ev if e["type"] == "note_on" and e["ch"] == ch and e["data1"] == note)

    frames = motif_library_flow()
    # Each gesture is a press frame followed by a neutral release. Snapshot the
    # mapper after the pair so later gestures do not overwrite earlier checks.
    snaps = []
    if len(frames) % 2:
        issues.append(f"library motif length {len(frames)} is not press/release pairs")
    for index in range(0, len(frames) - (len(frames) % 2), 2):
        ev = mapper.update(frames[index], 20)
        ev += mapper.update(frames[index + 1], 20)
        snaps.append({
            "ev": ev,
            "stage": mapper.library_stage,
            "deck": mapper.library_deck,
            "active": mapper.active_deck,
            "focus": mapper.focus,
            "event": mapper.last_event,
            "xfade": mapper.knob_value(2, 8),
        })

    def _need(step: int, label: str, pred) -> None:
        if step >= len(snaps):
            issues.append(f"step {step} {label} missing from motif")
            return
        snap = snaps[step]
        if not pred(snap):
            issues.append(
                f"step {step} {label} (stage={snap['stage']} deck={snap['deck']} "
                f"active={snap['active']} focus={snap['focus']} event={snap['event']})"
            )

    def _quiet(snap) -> bool:
        return not snap["ev"]

    # 0 Start -> Tracks. Focus stays on the Crossfader. library_deck follows active deck.
    _need(0, "enter Tracks note 48", lambda s:
          s["stage"] == LIB_TRACKS and s["deck"] == 1 and s["active"] == 1
          and s["focus"] == focus0 and s["event"] == "LIBRARY D1" and _ons(s["ev"], 2, 48) == 1
          and _ons(s["ev"], 0, 44) == 0)
    # 1 Right stick frozen on the Crossfader knob.
    _need(1, "right stick frozen", lambda s:
          not any(e["type"] == "cc" for e in s["ev"]) and s["xfade"] == 64 and s["stage"] == LIB_TRACKS)
    # 2-4 Tracks browse: up 44, down 45, right refocus 48.
    _need(2, "tracks up", lambda s: s["stage"] == LIB_TRACKS and _ons(s["ev"], 2, 44) == 1)
    _need(3, "tracks down", lambda s: s["stage"] == LIB_TRACKS and _ons(s["ev"], 2, 45) == 1)
    _need(4, "tracks right refocus", lambda s: s["stage"] == LIB_TRACKS and _ons(s["ev"], 2, 48) == 1)
    # 5 Left stick left opens Sidebar.
    _need(5, "left opens sidebar", lambda s:
          s["stage"] == LIB_SIDEBAR and s["event"] == "LIBRARY SIDEBAR"
          and _ons(s["ev"], 2, 49) == 1 and _ons(s["ev"], 0, 46) == 0)
    _need(6, "sidebar up", lambda s: s["stage"] == LIB_SIDEBAR and _ons(s["ev"], 2, 44) == 1)
    _need(7, "sidebar down", lambda s: s["stage"] == LIB_SIDEBAR and _ons(s["ev"], 2, 45) == 1)
    _need(8, "sidebar left", lambda s: s["stage"] == LIB_SIDEBAR and _ons(s["ev"], 2, 51) == 1)
    _need(9, "sidebar right", lambda s: s["stage"] == LIB_SIDEBAR and _ons(s["ev"], 2, 52) == 1)
    # 10 A opens Tracks (libraryEnter) and does not Load.
    _need(10, "sidebar A", lambda s:
          s["stage"] == LIB_TRACKS and s["event"] == "LIBRARY TRACKS"
          and _ons(s["ev"], 2, 50) == 1 and _ons(s["ev"], 0, 44) == 0 and _ons(s["ev"], 1, 44) == 0)
    # 11 A opens DeckPick with no MIDI.
    _need(11, "tracks A deck pick", lambda s:
          s["stage"] == LIB_DECKPICK and s["event"] == "PICK DECK" and s["deck"] == 1 and _quiet(s))
    # 12 Stick right picks deck 2 with no MIDI. 13 B returns to Tracks, no Load.
    _need(12, "stick right deck 2", lambda s: s["stage"] == LIB_DECKPICK and s["deck"] == 2 and _quiet(s))
    _need(13, "B back to tracks", lambda s:
          s["stage"] == LIB_TRACKS and _ons(s["ev"], 2, 48) == 1
          and _ons(s["ev"], 0, 44) == 0 and _ons(s["ev"], 0, 46) == 0 and _ons(s["ev"], 1, 46) == 0)
    _need(14, "reopen deck pick", lambda s:
          s["stage"] == LIB_DECKPICK and s["event"] == "PICK DECK" and _quiet(s))
    _need(15, "stick left deck 1", lambda s: s["stage"] == LIB_DECKPICK and s["deck"] == 1 and _quiet(s))
    _need(16, "dpad up toggles to 2", lambda s: s["deck"] == 2 and s["focus"] == focus0 and _quiet(s))
    _need(17, "dpad down toggles to 1", lambda s: s["deck"] == 1 and _quiet(s))
    _need(18, "M2 picks deck 2", lambda s:
          s["deck"] == 2 and s["focus"] == focus0 and s["stage"] == LIB_DECKPICK)
    _need(19, "M1 picks deck 1", lambda s:
          s["deck"] == 1 and s["focus"] == focus0 and s["stage"] == LIB_DECKPICK)
    _need(20, "LB selects deck 1", lambda s:
          s["active"] == 1 and s["deck"] == 1 and s["focus"] == focus0)
    _need(21, "RB selects deck 2", lambda s:
          s["active"] == 2 and s["deck"] == 2 and s["focus"] == focus0 and s["stage"] == LIB_DECKPICK)
    _need(22, "B to tracks after RB", lambda s: s["stage"] == LIB_TRACKS and _ons(s["ev"], 2, 48) == 1)
    _need(23, "deck pick copies active deck", lambda s:
          s["stage"] == LIB_DECKPICK and s["deck"] == 2 and _quiet(s))
    _need(24, "A loads D2 and exits", lambda s:
          s["stage"] == LIB_OFF and s["active"] == 2 and s["event"] == "LOAD D2"
          and s["focus"] == focus0 and _ons(s["ev"], 1, 44) == 1 and _ons(s["ev"], 0, 44) == 0)
    _need(25, "Start re-enters on deck 2", lambda s:
          s["stage"] == LIB_TRACKS and s["deck"] == 2 and s["event"] == "LIBRARY D2"
          and _ons(s["ev"], 2, 48) == 1)
    _need(26, "X inside library does not load", lambda s:
          s["stage"] == LIB_TRACKS and _ons(s["ev"], 0, 44) == 0 and _ons(s["ev"], 1, 44) == 0)
    _need(27, "B to sidebar", lambda s:
          s["stage"] == LIB_SIDEBAR and _ons(s["ev"], 2, 49) == 1 and _ons(s["ev"], 1, 46) == 0)
    _need(28, "sidebar B exits with no beatloop", lambda s:
          s["stage"] == LIB_OFF and _quiet(s) and _ons(s["ev"], 0, 46) == 0 and _ons(s["ev"], 1, 46) == 0)
    _need(29, "Start enters again", lambda s: s["stage"] == LIB_TRACKS and _ons(s["ev"], 2, 48) == 1)
    _need(30, "Y swallowed", lambda s:
          s["focus"] == focus0 and _ons(s["ev"], 0, 38) == 0 and _ons(s["ev"], 1, 38) == 0
          and s["stage"] == LIB_TRACKS)
    _need(31, "Start exits with no note", lambda s:
          s["stage"] == LIB_OFF and _quiet(s) and s["focus"] == focus0)
    results.append(_result(
        "invariant: 3-stage library browser and DeckPick load",
        "fail" if issues else "pass",
        "Start opens Tracks; Sidebar and DeckPick walk with B-back; A loads the picked deck"
        if not issues else "; ".join(issues[:8]),
        "Start enters Tracks (stage 2) and emits ch2 note 48. Left opens Sidebar (note 49). "
        "Sidebar A emits note 50 and returns to Tracks. Tracks A opens DeckPick with no Load. "
        "Stick, D-pad, LB/RB, and M1/M2 pick the deck. DeckPick A emits note 44 on that deck "
        "channel and exits. B steps back and never emits beatloop note 46. X and Y stay gated.",
        None if not issues else scenario_from_pads("repro-library-flow", frames),
        {"focus": mapper.focus, "stage": mapper.library_stage, "active": mapper.active_deck,
         "event": mapper.last_event},
        started,
    ))

    started = time.perf_counter()
    mapper = SpecMapper()
    vs_frames = motif_vol_swap()
    vs_issues = []
    seen_active = False
    vs_events: list[dict] = []
    prev_cc7 = {0: mapper.knob_value(0, 7), 1: mapper.knob_value(1, 7)}
    opp_pairs = 0
    for pad in vs_frames:
        ev = mapper.update(pad, 20)
        vs_events.extend(ev)
        if pad.lb and pad.rb:
            if mapper.vol_swap_active:
                seen_active = True
            else:
                vs_issues.append("vol_swap_active was False while LB+RB held")
        d1_now = mapper.knob_value(0, 7)
        d2_now = mapper.knob_value(1, 7)
        if d1_now != prev_cc7[0] and d2_now != prev_cc7[1]:
            if (d1_now - prev_cc7[0]) * (d2_now - prev_cc7[1]) < 0:
                opp_pairs += 1
        prev_cc7[0], prev_cc7[1] = d1_now, d2_now
    if not seen_active:
        vs_issues.append("vol_swap_active never engaged")
    if mapper.vol_swap_active:
        vs_issues.append("vol_swap_active stayed True after bumper release")
    if opp_pairs < 2:
        vs_issues.append(f"expected opposite-direction CC 7 moves on both swings, saw {opp_pairs}")
    if mapper.focus != "D1_PLAY" or mapper.active_deck != 1:
        vs_issues.append(f"nav freeze or bumper-release suppression failed (focus={mapper.focus}, deck={mapper.active_deck})")
    if any(e["type"] in ("note_on", "note_off") and int(e["data1"]) == 56 for e in vs_events):
        vs_issues.append("LB+RB+RightStick emitted scratch note 56")
    results.append(_result(
        "invariant: LB+RB+RightStick dual-volume lever swap",
        "fail" if vs_issues else "pass",
        f"{opp_pairs} opposite-direction ch0/ch1 CC 7 pairs; nav frozen; no mirror jump on release"
        if not vs_issues else "; ".join(vs_issues[:8]),
        "While LB+RB is held outside Library Mode, set vol_swap_active, freeze left-stick nav, "
        "and move ch0 CC 7 and ch1 CC 7 in opposite directions at 3x speed. Suppress mirror jump on release.",
        None if not vs_issues else scenario_from_pads("repro-vol-swap", vs_frames),
        {"focus": mapper.focus, "opp_pairs": opp_pairs, "d1": mapper.knob_value(0, 7), "d2": mapper.knob_value(1, 7)},
        started,
    ))

    started = time.perf_counter()
    dc_frames = motif_drop_cut()
    dc_mapper, dc_events, _dcx = _play(dc_frames)
    dc_issues = stuck_note_issues(dc_events, notes=(66, 67), channels=(0, 1))
    # Verify exact sequence of all 4 combos (note_on + note_off + CC 7 0/100 + ch2 CC 8 64).
    expected_combos = [
        (0, 1, 66),  # D1 -> X+B -> D2 Play
        (1, 0, 67),  # D2 -> X+A -> D1 HC1
        (0, 1, 67),  # D1 -> X+A -> D2 HC1
        (1, 0, 66),  # D2 -> X+B -> D1 Play
    ]
    seen_combos = []
    for idx, ev in enumerate(dc_events):
        if ev["type"] == "note_on" and int(ev["data1"]) in (66, 67):
            to_ch = int(ev["ch"])
            from_ch = 1 - to_ch
            note = int(ev["data1"])
            seen_combos.append((from_ch, to_ch, note))
            pre = dc_events[max(0, idx - 3):idx]
            has_cut = any(e["type"] == "cc" and e["ch"] == from_ch and e["data1"] == 7 and e["data2"] == 0 for e in pre)
            has_up = any(e["type"] == "cc" and e["ch"] == to_ch and e["data1"] == 7 and e["data2"] == 100 for e in pre)
            has_xf = any(e["type"] == "cc" and e["ch"] == 2 and e["data1"] == 8 and e["data2"] == 64 for e in pre)
            if not (has_cut and has_up and has_xf):
                dc_issues.append(f"drop-cut ch{to_ch} note {note} missing CC 7 0/100 or CC 8=64 ({pre})")
    if seen_combos != expected_combos:
        dc_issues.append(f"drop-cut combo trace {seen_combos}, expected {expected_combos}")
    if any(e["type"] == "note_on" and int(e["data1"]) == 46 for e in dc_events):
        dc_issues.append("X+B drop-cut emitted stray beatloop note 46")
    if any(_is_x_track_load(e) for e in dc_events):
        dc_issues.append("X release after drop-cut fired Track Load note 44")
    if dc_mapper.focus != "D1_PLAY" or dc_mapper.active_deck != 1:
        dc_issues.append(f"drop-cut end focus={dc_mapper.focus} deck={dc_mapper.active_deck}, expected D1_PLAY/1")
    results.append(_result(
        "invariant: X+B/X+A drop-cut combos suppress Load & Beatloop",
        "fail" if dc_issues else "pass",
        "all 4 drop-cuts paired notes 66/67, cut CC 7 0/100, centered CC 8=64, mirrored focus; no 44/46"
        if not dc_issues else "; ".join(dc_issues[:8]),
        "Hold X then press B (note 66 Play) or A (note 67 HC1+Play): set x_used_for_loop, cut outgoing "
        "CC 7=0, raise incoming CC 7=100, center ch2 CC 8=64, mirror focus to incoming deck, and suppress "
        "both beatloop note 46 and Track Load note 44 on X release.",
        None if not dc_issues else scenario_from_pads("repro-drop-cut", dc_frames),
        {"combos": seen_combos, "focus": dc_mapper.focus, "event": dc_mapper.last_event},
        started,
    ))

    started = time.perf_counter()
    rr_frames = motif_relative_rate()
    rr_mapper = SpecMapper()
    rr_events: list[dict] = []
    rr_issues: list[str] = []
    accum_cleared = {0: False, 1: False}
    for pad in rr_frames:
        ev = rr_mapper.update(pad, 20)
        rr_events.extend(ev)
        if pad.righty == 0.0 and rr_mapper.focus == "D1_RATE" and rr_mapper.rate_accum[0] == 0.0:
            accum_cleared[0] = True
        if pad.righty == 0.0 and rr_mapper.focus == "D2_RATE" and rr_mapper.rate_accum[1] == 0.0:
            accum_cleared[1] = True
    ch0_cc10 = [int(e["data2"]) for e in rr_events if e["type"] == "cc" and int(e["ch"]) == 0 and int(e["data1"]) == 10]
    ch1_cc10 = [int(e["data2"]) for e in rr_events if e["type"] == "cc" and int(e["ch"]) == 1 and int(e["data1"]) == 10]
    if len(ch0_cc10) < 5 or any(v <= 64 for v in ch0_cc10[:-1]) or ch0_cc10[-1] != 64:
        rr_issues.append(f"D1 relative CC 10 trace unexpected: {ch0_cc10}")
    elif not any(ch0_cc10[i] == ch0_cc10[i - 1] for i in range(1, len(ch0_cc10) - 1)):
        rr_issues.append(f"D1 relative CC 10 ticks were deduplicated: {ch0_cc10}")
    if len(ch1_cc10) < 5 or any(v >= 64 for v in ch1_cc10[:-1]) or ch1_cc10[-1] != 64:
        rr_issues.append(f"D2 relative CC 10 trace unexpected: {ch1_cc10}")
    elif not any(ch1_cc10[i] == ch1_cc10[i - 1] for i in range(1, len(ch1_cc10) - 1)):
        rr_issues.append(f"D2 relative CC 10 ticks were deduplicated: {ch1_cc10}")
    if rr_mapper.knob_value(0, 10) != 64 or rr_mapper.knob_value(1, 10) != 64:
        rr_issues.append(f"R3 did not reset latched rate knobs to 64 (d1={rr_mapper.knob_value(0, 10)}, d2={rr_mapper.knob_value(1, 10)})")
    if rr_mapper.rate_accum != [0.0, 0.0] or not all(accum_cleared.values()):
        rr_issues.append(f"rate_accum was not cleared on neutral/R3 ({rr_mapper.rate_accum})")
    results.append(_result(
        "invariant: relative CC 10 tempo/rate lever + R3 reset 64",
        "fail" if rr_issues else "pass",
        f"D1 ticks={ch0_cc10[:-1]}->64; D2 ticks={ch1_cc10[:-1]}->64; non-dedup and rate_accum reset"
        if not rr_issues else "; ".join(rr_issues[:8]),
        "On D1_RATE/D2_RATE, accumulate fractional right-stick ticks in rate_accum[ch] and emit "
        "every non-zero delta unconditionally as CC 10 = 64 + delta (never 64). Clear rate_accum[ch] "
        "when stick returns to deadzone or on R3 quick reset (which emits CC 10 = 64).",
        None if not rr_issues else scenario_from_pads("repro-relative-rate", rr_frames),
        {"ch0_cc10": ch0_cc10, "ch1_cc10": ch1_cc10, "focus": rr_mapper.focus},
        started,
    ))
    return results


# ---------------------------------------------------------------------------
# Simulator client, contract model, contract oracles
# ---------------------------------------------------------------------------

class SimError(Exception):
    def __init__(self, message: str, reply: Any = None):
        super().__init__(message)
        self.reply = reply


class SimClient:
    def __init__(self, path: str = SOCK_PATH, timeout: float = 2.0):
        self.path = path
        self.timeout = timeout
        self.sock: Optional[socket.socket] = None
        self._buf = b""

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self.path)
        self.sock = sock
        self._buf = b""

    def close(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            finally:
                self.sock = None
                self._buf = b""

    def request(self, cmd: dict) -> dict:
        if self.sock is None:
            self.connect()
        assert self.sock is not None
        self.sock.sendall((json.dumps(cmd, separators=(",", ":")) + "\n").encode())
        while b"\n" not in self._buf:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise SimError("simulator closed the socket")
            self._buf += chunk
        line, self._buf = self._buf.split(b"\n", 1)
        if not line.strip():
            raise SimError("empty reply")
        try:
            reply = json.loads(line.decode())
        except json.JSONDecodeError as exc:
            raise SimError(f"reply is not JSON: {line[:200]!r}") from exc
        if not isinstance(reply, dict):
            raise SimError("reply is not a JSON object", reply)
        return reply


def unwrap_state(reply: dict) -> Optional[dict]:
    if reply.get("ok") is False:
        raise SimError(str(reply.get("error") or reply.get("message") or "command failed"), reply)
    state = reply.get("state")
    if isinstance(state, dict):
        return state
    if any(key in reply for key in ("axes", "buttons", "model", "hz")):
        return reply
    return None


def to_wire(step: dict) -> dict:
    """Scenario step -> one socket command. Args are lifted to the top level."""
    cmd = {"cmd": step["cmd"]}
    args = step.get("args") or {}
    if isinstance(args, dict):
        for key, value in args.items():
            cmd.setdefault(key, value)
    for key in ("button", "ms", "mode", "layout", "type", "m1", "m2", "buttons", "axes",
                "speed", "color"):
        if key in step and key not in cmd:
            cmd[key] = step[key]
    return cmd


def scenario_document(name: str, steps: list[dict], source: str = "x15-loop-shrinker") -> dict:
    norm = []
    for step in steps:
        norm.append({
            "delay_ms": int(step.get("delay_ms", 1)),
            "cmd": step["cmd"],
            "args": step.get("args") or {},
            "expected_notes": list(step.get("expected_notes") or []),
        })
    return {"name": name, "source": source, "steps": norm}


class UdpTap:
    def __init__(self, host: str, port: int):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind((host, port))
        self.sock.setblocking(False)
        self.port = self.sock.getsockname()[1]
        self.packets: list[dict] = []
        self.errors: list[str] = []

    def poll(self) -> None:
        while True:
            try:
                data, _addr = self.sock.recvfrom(65535)
            except BlockingIOError:
                break
            except OSError as exc:
                self.errors.append(str(exc))
                break
            try:
                msg = json.loads(data.decode())
            except json.JSONDecodeError:
                self.errors.append(f"non-json udp {data[:80]!r}")
                continue
            if isinstance(msg, dict):
                self.packets.append(msg)

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


def axis_violations(state: dict) -> list[str]:
    axes = state.get("axes")
    if not isinstance(axes, dict):
        return ["state.axes missing"]
    bad = []
    for key in STICK_AXES:
        if key not in axes:
            bad.append(f"missing {key}")
            continue
        try:
            value = float(axes[key])
        except (TypeError, ValueError):
            bad.append(f"{key}={axes[key]!r}")
            continue
        if value != value or value < -1.0 - 1e-6 or value > 1.0 + 1e-6:
            bad.append(f"{key}={value} outside [-1, 1]")
    for key in TRIGGER_AXES:
        if key not in axes:
            bad.append(f"missing {key}")
            continue
        try:
            value = float(axes[key])
        except (TypeError, ValueError):
            bad.append(f"{key}={axes[key]!r}")
            continue
        if value != value or value < -1e-6 or value > 1.0 + 1e-6:
            bad.append(f"{key}={value} outside [0, 1]")
    raw = state.get("raw_axes") if isinstance(state.get("raw_axes"), dict) else state.get("hall")
    if isinstance(raw, dict):
        for key in STICK_AXES:
            if key in raw and not (HALL_STICK_RAW[0] <= int(raw[key]) <= HALL_STICK_RAW[1]):
                bad.append(f"raw {key}={raw[key]} outside int16 hall range")
        for key in TRIGGER_AXES:
            if key in raw and not (HALL_TRIGGER_RAW[0] <= int(raw[key]) <= HALL_TRIGGER_RAW[1]):
                bad.append(f"raw {key}={raw[key]} outside trigger hall range 0..32767")
    return bad


def contract_violations(state: dict) -> list[str]:
    bad = list(axis_violations(state))
    if state.get("hz") != 1000:
        bad.append(f"hz={state.get('hz')!r}, expected 1000")
    if state.get("mode") not in MODES:
        bad.append(f"mode={state.get('mode')!r}")
    if state.get("layout") not in LAYOUTS:
        bad.append(f"layout={state.get('layout')!r}")
    if state.get("fault") not in FAULTS:
        bad.append(f"fault={state.get('fault')!r}")
    if not isinstance(state.get("connected"), bool):
        bad.append(f"connected={state.get('connected')!r}")
    remap = state.get("remap")
    if not isinstance(remap, dict):
        bad.append("remap missing")
    else:
        for key in ("m1", "m2"):
            if remap.get(key) not in BUTTONS:
                bad.append(f"remap.{key}={remap.get(key)!r}")
    buttons = state.get("buttons")
    if not isinstance(buttons, dict):
        bad.append("buttons missing")
    else:
        for key in BUTTONS:
            if key not in buttons:
                bad.append(f"buttons.{key} missing")
            elif buttons[key] not in (0, 1, True, False):
                bad.append(f"buttons.{key}={buttons[key]!r}")
    if state.get("model") not in (None, "EasySMX-X15"):
        bad.append(f"model={state.get('model')!r}")
    return bad


class SimContractModel:
    """In-process device that already obeys the socket contract. Dry-run stand-in."""

    def __init__(self, clamp: bool = True):
        self.clamp = clamp
        self.lock = threading.Lock()
        self._press_timers: list[threading.Timer] = []
        self._boot()

    def _boot(self) -> None:
        self.direct = {name: 0 for name in BUTTONS}
        self.axes = {name: 0.0 for name in AXES}
        self.mode = "dongle_24g"
        self.layout = "pc_xinput"
        self.fault = "none"
        self.connected = True
        self.remap = {"m1": "dpad_left", "m2": "dpad_right"}
        self.hz = 1000
        self.seq = 0
        self.rumble = {"left": 0, "right": 0}
        self.turbo = {"button": "", "speed": 0}
        self.rgb = {"mode": "solid", "color": "#22d3ee"}
        self.uinput_active = False
        self.model = "EasySMX-X15"
        self.vid = "045e"
        self.pid = "028e"
        self.dongle = "1a34:f517"

    def close(self) -> None:
        for timer in self._press_timers:
            timer.cancel()
        self._press_timers.clear()

    def _clamp_axis(self, key: str, value: float) -> float:
        if not self.clamp:
            return float(value)
        if key in TRIGGER_AXES:
            return min(1.0, max(0.0, float(value)))
        return min(1.0, max(-1.0, float(value)))

    def _buttons(self) -> dict:
        view = dict(self.direct)
        for paddle in ("m1", "m2"):
            if self.direct.get(paddle):
                target = self.remap.get(paddle)
                if target in view:
                    view[target] = 1
        return view

    def snapshot(self) -> dict:
        self.seq += 1
        return {
            "model": self.model,
            "vid": self.vid,
            "pid": self.pid,
            "dongle": self.dongle,
            "mode": self.mode,
            "layout": self.layout,
            "connected": self.connected and self.fault != "disconnect",
            "hz": self.hz,
            "seq": self.seq,
            "fault": self.fault,
            "rumble": dict(self.rumble),
            "turbo": dict(self.turbo),
            "rgb": dict(self.rgb),
            "buttons": self._buttons(),
            "axes": dict(self.axes),
            "remap": dict(self.remap),
            "uinput_active": self.uinput_active,
        }

    def apply(self, cmd: dict) -> dict:
        with self.lock:
            name = cmd.get("cmd")
            if name == "reset":
                clamp = self.clamp
                self._boot()
                self.clamp = clamp
                return self.snapshot()
            if name == "state":
                return self.snapshot()
            if name == "set":
                for key, value in (cmd.get("buttons") or {}).items():
                    if key in self.direct:
                        self.direct[key] = 1 if value else 0
                for key, value in (cmd.get("axes") or {}).items():
                    if key in self.axes:
                        self.axes[key] = self._clamp_axis(key, float(value))
                return self.snapshot()
            if name == "press":
                button = cmd.get("button")
                if button not in self.direct:
                    raise ValueError(f"unknown button {button}")
                ms = int(cmd.get("ms") or 80)
                self.direct[button] = 1
                snap = self.snapshot()

                def _release(btn=button):
                    with self.lock:
                        self.direct[btn] = 0

                timer = threading.Timer(max(ms, 1) / 1000.0, _release)
                timer.daemon = True
                self._press_timers.append(timer)
                timer.start()
                return snap
            if name == "mode":
                mode = cmd.get("mode")
                if mode not in MODES:
                    raise ValueError(f"unknown mode {mode}")
                self.mode = mode
                return self.snapshot()
            if name == "layout":
                layout = cmd.get("layout")
                if layout not in LAYOUTS:
                    raise ValueError(f"unknown layout {layout}")
                self.layout = layout
                return self.snapshot()
            if name == "fault":
                kind = cmd.get("type", cmd.get("fault"))
                if kind not in FAULTS:
                    raise ValueError(f"unknown fault {kind}")
                self.fault = kind
                if kind == "usbc_rumble_loop":
                    self.rumble = {"left": 255, "right": 255}
                if kind == "none":
                    self.rumble = {"left": 0, "right": 0}
                return self.snapshot()
            if name == "remap":
                proposed = dict(self.remap)
                for key in ("m1", "m2"):
                    if key in cmd and cmd[key] is not None:
                        if cmd[key] not in BUTTONS:
                            raise ValueError(f"remap target {cmd[key]!r} is not a button")
                        proposed[key] = cmd[key]
                self.remap = proposed
                return self.snapshot()
            if name == "turbo":
                speed = int(cmd.get("speed") or 0)
                if speed not in (0, 1, 2, 3):
                    raise ValueError("turbo speed must be 0..3")
                self.turbo = {"button": str(cmd.get("button") or ""), "speed": speed}
                return self.snapshot()
            if name == "rgb":
                mode = cmd.get("mode") or "solid"
                if mode not in ("rainbow", "solid", "off"):
                    raise ValueError(f"unknown rgb mode {mode}")
                color = cmd.get("color") or self.rgb["color"]
                self.rgb = {"mode": mode, "color": color}
                return self.snapshot()
            raise ValueError(f"unknown cmd {name}")


def serve_contract(path: str, model: SimContractModel, udp_port: int, stop: threading.Event) -> None:
    """Tiny newline-JSON stand-in so contract oracles can be tested with no x15-sim."""
    if os.path.exists(path):
        os.unlink(path)
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(path)
    srv.listen(8)
    srv.settimeout(0.2)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)

    def emit(state: dict) -> None:
        try:
            udp.sendto(json.dumps(state).encode(), (UDP_HOST, udp_port))
        except OSError:
            pass

    def handle(conn: socket.socket) -> None:
        buf = b""
        conn.settimeout(1.0)
        try:
            while not stop.is_set():
                try:
                    data = conn.recv(65536)
                except socket.timeout:
                    continue
                if not data:
                    break
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    if not line.strip():
                        continue
                    try:
                        cmd = json.loads(line.decode())
                        state = model.apply(cmd)
                        reply = {"ok": True, "state": state}
                    except (ValueError, TypeError, KeyError) as exc:
                        try:
                            state = model.snapshot()
                        except Exception:
                            state = {}
                        reply = {"ok": False, "error": str(exc), "state": state}
                    emit(reply.get("state") or {})
                    conn.sendall((json.dumps(reply) + "\n").encode())
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    try:
        while not stop.is_set():
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            threading.Thread(target=handle, args=(conn,), daemon=True).start()
    finally:
        srv.close()
        udp.close()
        model.close()
        if os.path.exists(path):
            try:
                os.unlink(path)
            except OSError:
                pass


def _state(client: SimClient) -> dict:
    reply = client.request({"cmd": "state"})
    state = unwrap_state(reply)
    if not isinstance(state, dict):
        raise SimError("state reply has no state object", reply)
    return state


def _try_cmd(client: SimClient, cmd: dict) -> tuple[Optional[dict], Optional[str]]:
    try:
        reply = client.request(cmd)
    except SimError as exc:
        return None, str(exc)
    try:
        return unwrap_state(reply), None
    except SimError as exc:
        return None, str(exc)


def run_sim_contract_checks(sock_path: str, udp_port: int = UDP_PORT, require_udp: bool = True,
                            tap: Optional[UdpTap] = None) -> list[OracleResult]:
    own_tap = tap is None
    results: list[OracleResult] = []
    if own_tap:
        try:
            tap = UdpTap(UDP_HOST, udp_port)
        except OSError as exc:
            return [_result(
                "sim connect/disconnect",
                "fail",
                f"cannot bind UDP {UDP_HOST}:{udp_port}: {exc}",
                f"Free UDP port {udp_port} and point x15-sim telemetry at {UDP_HOST}:{udp_port}.",
            )]
    assert tap is not None
    client = SimClient(sock_path, timeout=2.0)
    try:
        results.append(_check_connect(client))
        if results[-1].status == "fail":
            for name in (
                "sim 1000Hz Hall-effect axis bounds",
                "sim M1/M2 remap fidelity",
                "sim mode switch",
                "sim fault injection and recovery",
            ):
                results.append(_result(name, "skip", "socket connect failed", results[-1].remediation))
            return results
        results.append(_check_hall(client, tap, require_udp))
        results.append(_check_remap(client, tap))
        results.append(_check_mode(client))
        results.append(_check_fault(client))
        return results
    finally:
        client.close()
        if own_tap:
            tap.close()


def _check_connect(client: SimClient) -> OracleResult:
    started = time.perf_counter()
    try:
        client.connect()
        state = _state(client)
        client.close()
        client.connect()
        reset_state, err = _try_cmd(client, {"cmd": "reset"})
        state2 = _state(client)
        client.close()
    except (SimError, OSError, ConnectionError) as exc:
        return _result(
            "sim connect/disconnect", "fail", str(exc),
            "Run `x15-sim --headless --hz 1000 --socket /tmp/easysmx-x15-sim.sock --no-uinput` "
            "and answer each JSON line with one JSON line.",
            started=started,
        )
    problems = []
    if err:
        problems.append(f"reset failed: {err}")
    for label, snap in (("first", state), ("reconnected", state2)):
        if snap.get("model") != "EasySMX-X15":
            problems.append(f"{label} model={snap.get('model')!r}")
        if snap.get("vid") != "045e" or snap.get("pid") != "028e":
            problems.append(f"{label} identity vid/pid {snap.get('vid')}/{snap.get('pid')}")
        if snap.get("dongle") != "1a34:f517":
            problems.append(f"{label} dongle={snap.get('dongle')!r}")
        if snap.get("connected") is not True:
            problems.append(f"{label} connected={snap.get('connected')!r}")
    if reset_state is not None and reset_state.get("connected") is not True:
        problems.append("reset left the device disconnected")
    return _result(
        "sim connect/disconnect",
        "fail" if problems else "pass",
        "reconnect + reset round-trip on the unix socket" if not problems else "; ".join(problems),
        "Accept a second connection after the client disconnects. `reset` restores "
        "connected=true, model EasySMX-X15, vid 045e, pid 028e, dongle 1a34:f517.",
        evidence={"seq": state2.get("seq")},
        started=started,
    )


_HALL_PROBES = (
    {"lx": 0.0, "ly": 0.0, "rx": 0.0, "ry": 0.0, "lt": 0.0, "rt": 0.0},
    {"lx": -1.0, "ly": -1.0, "rx": 1.0, "ry": 1.0, "lt": 0.0, "rt": 1.0},
    {"lx": 1.0, "ly": 0.25, "rx": -0.5, "ry": 0.0, "lt": 0.5, "rt": 0.0},
    {"lx": 2.5, "ly": -3.0, "rx": 9.0, "ry": -40.0, "lt": -0.2, "rt": 1.7},
)


def _check_hall(client: SimClient, tap: UdpTap, require_udp: bool) -> OracleResult:
    started = time.perf_counter()
    steps = []
    observed = []
    try:
        client.request({"cmd": "reset"})
    except SimError as exc:
        return _result("sim 1000Hz Hall-effect axis bounds", "fail", str(exc),
                       "reset must succeed before axis probes.", started=started)
    for probe in _HALL_PROBES:
        step = {"delay_ms": 1, "cmd": "set", "args": {"axes": probe, "buttons": {}}, "expected_notes": []}
        steps.append(step)
        _try_cmd(client, to_wire(step))
        try:
            state = _state(client)
        except SimError as exc:
            return _result("sim 1000Hz Hall-effect axis bounds", "fail", str(exc),
                           "Every set must leave a readable state document.", started=started)
        observed.append({"probe": probe, "axes": state.get("axes"), "hz": state.get("hz"),
                         "bad": contract_violations(state)})
    time.sleep(0.05)
    tap.poll()
    if require_udp and not tap.packets:
        time.sleep(0.35)
        tap.poll()
    udp_bad = []
    for packet in tap.packets:
        udp_bad.extend(contract_violations(packet))
    try:
        final = _state(client)
    except SimError as exc:
        final = {}
        udp_bad.append(str(exc))
    problems = []
    for row in observed:
        problems.extend(row["bad"])
    if require_udp and not tap.packets:
        problems.append(f"no UDP telemetry received on {UDP_HOST}:{tap.port}")
    problems.extend(udp_bad[:8])
    if isinstance(final, dict) and final:
        if final.get("hz") != 1000:
            problems.append(f"final hz={final.get('hz')!r}")
    # Dedup while keeping order.
    dedup = list(dict.fromkeys(problems))
    repro = None
    if dedup:
        def fails(subset: list[dict]) -> bool:
            if not subset:
                return False
            try:
                client.request({"cmd": "reset"})
            except SimError:
                return True
            for step in subset:
                _try_cmd(client, to_wire(step))
                try:
                    state = _state(client)
                except SimError:
                    return True
                if axis_violations(state) or state.get("hz") != 1000:
                    return True
            return False

        shrunk = shrink_steps(steps, fails)
        if shrunk:
            repro = scenario_document("repro-hall-axis-bounds", shrunk)
    detail = (
        f"sticks clamped to [-1, 1], triggers to [0, 1], hz=1000, udp packets={len(tap.packets)}"
        if not dedup else "; ".join(dedup[:8])
    )
    return _result(
        "sim 1000Hz Hall-effect axis bounds",
        "fail" if dedup else "pass",
        detail,
        "Clamp Hall sticks to [-1, 1] (raw int16 -32768..32767) and triggers to [0, 1] "
        "(raw 0..32767) before the state reply and before UDP 45822. Keep hz at 1000. "
        "Out-of-range sets are rejected or clamped; they must not echo.",
        repro,
        {"probes": len(steps), "udp": len(tap.packets), "udp_errors": tap.errors[:4]},
        started,
    )


def _button_on(value: Any) -> bool:
    return value in (1, True)


def _check_remap(client: SimClient, tap: UdpTap) -> OracleResult:
    started = time.perf_counter()
    problems = []
    try:
        client.request({"cmd": "reset"})
        client.request({"cmd": "remap", "m1": "dpad_left", "m2": "dpad_right"})
        state = _state(client)
        if (state.get("remap") or {}).get("m1") != "dpad_left" or (state.get("remap") or {}).get("m2") != "dpad_right":
            problems.append(f"default remap readback {state.get('remap')}")
        buttons = {name: 0 for name in BUTTONS}
        buttons["m1"] = 1
        client.request({"cmd": "set", "buttons": buttons})
        state = _state(client)
        view = state.get("buttons") or {}
        if not _button_on(view.get("m1")) or not _button_on(view.get("dpad_left")):
            problems.append(f"M1 held did not assert dpad_left (buttons m1={view.get('m1')} dpad_left={view.get('dpad_left')})")
        client.request({"cmd": "set", "buttons": {name: 0 for name in BUTTONS}})
        state = _state(client)
        view = state.get("buttons") or {}
        if _button_on(view.get("m1")) or _button_on(view.get("dpad_left")):
            problems.append("M1 release left dpad_left or m1 asserted")
        client.request({"cmd": "remap", "m1": "a", "m2": "y"})
        buttons = {name: 0 for name in BUTTONS}
        buttons["m1"] = 1
        buttons["m2"] = 1
        client.request({"cmd": "set", "buttons": buttons})
        state = _state(client)
        view = state.get("buttons") or {}
        remap = state.get("remap") or {}
        if remap.get("m1") != "a" or remap.get("m2") != "y":
            problems.append(f"remap table did not stick: {remap}")
        if not _button_on(view.get("a")) or not _button_on(view.get("y")):
            problems.append(f"remap targets not asserted (a={view.get('a')} y={view.get('y')})")
        rejected, err = _try_cmd(client, {"cmd": "remap", "m1": "not_a_button"})
        state = _state(client)
        if (state.get("remap") or {}).get("m1") == "not_a_button":
            problems.append("invalid remap target was stored")
        if err is None and rejected and (rejected.get("remap") or {}).get("m1") == "not_a_button":
            problems.append("invalid remap was accepted")
        client.request({"cmd": "remap", "m1": "dpad_left", "m2": "dpad_right"})
        client.request({"cmd": "set", "buttons": {name: 0 for name in BUTTONS}})
        tap.poll()
        udp_remap = [p.get("remap") for p in tap.packets if isinstance(p.get("remap"), dict)]
        if udp_remap and udp_remap[-1].get("m1") not in BUTTONS:
            problems.append(f"udp remap {udp_remap[-1]}")
    except (SimError, OSError) as exc:
        problems.append(str(exc))
    repro = None
    if problems:
        repro = scenario_document("repro-m1-m2-remap", [
            {"delay_ms": 1, "cmd": "remap", "args": {"m1": "a", "m2": "y"}},
            {"delay_ms": 20, "cmd": "set", "args": {"buttons": {"m1": 1, "m2": 1}}},
            {"delay_ms": 1, "cmd": "state", "args": {}},
        ])
    return _result(
        "sim M1/M2 remap fidelity",
        "fail" if problems else "pass",
        "M1/M2 table round-trips and held paddles assert their targets" if not problems else "; ".join(problems),
        "Honor `remap` in state.remap and UDP. While M1 or M2 is held, also assert the mapped "
        "button (default M1=dpad_left, M2=dpad_right) so the virtual XInput pad matches the table. "
        "Reject unknown targets and keep the previous mapping.",
        repro,
        started=started,
    )


def _check_mode(client: SimClient) -> OracleResult:
    started = time.perf_counter()
    problems = []
    try:
        client.request({"cmd": "reset"})
        for mode in MODES:
            client.request({"cmd": "mode", "mode": mode})
            state = _state(client)
            if state.get("mode") != mode:
                problems.append(f"mode readback {state.get('mode')!r} != {mode}")
        for layout in LAYOUTS:
            client.request({"cmd": "layout", "layout": layout})
            state = _state(client)
            if state.get("layout") != layout:
                problems.append(f"layout readback {state.get('layout')!r} != {layout}")
        _try_cmd(client, {"cmd": "mode", "mode": "carrier_pigeon"})
        state = _state(client)
        if state.get("mode") not in MODES:
            problems.append(f"unknown mode stuck in state: {state.get('mode')!r}")
        client.request({"cmd": "mode", "mode": "dongle_24g"})
        client.request({"cmd": "layout", "layout": "pc_xinput"})
    except (SimError, OSError) as exc:
        problems.append(str(exc))
    repro = None
    if problems:
        repro = scenario_document("repro-mode-switch", [
            {"delay_ms": 1, "cmd": "mode", "args": {"mode": "bluetooth"}},
            {"delay_ms": 1, "cmd": "layout", "args": {"layout": "switch"}},
            {"delay_ms": 1, "cmd": "state", "args": {}},
        ])
    return _result(
        "sim mode switch",
        "fail" if problems else "pass",
        "dongle_24g/bluetooth/usb_c and pc_xinput/switch round-trip" if not problems else "; ".join(problems),
        "Implement `mode` (dongle_24g | bluetooth | usb_c) and `layout` (pc_xinput | switch). "
        "Unknown values must be rejected without changing the latched mode. "
        "The hardware chord B+Back+Start toggles layout; the socket command must do it explicitly.",
        repro,
        started=started,
    )


def _check_fault(client: SimClient) -> OracleResult:
    started = time.perf_counter()
    problems = []
    try:
        client.request({"cmd": "reset"})
        client.request({"cmd": "fault", "type": "disconnect"})
        state = _state(client)
        if state.get("fault") != "disconnect":
            problems.append(f"fault readback {state.get('fault')!r}")
        if state.get("connected") is not False:
            problems.append(f"disconnect left connected={state.get('connected')!r}")
        client.request({"cmd": "fault", "type": "usbc_rumble_loop"})
        state = _state(client)
        if state.get("fault") != "usbc_rumble_loop":
            problems.append(f"usbc fault readback {state.get('fault')!r}")
        client.request({"cmd": "fault", "type": "none"})
        client.request({"cmd": "mode", "mode": "dongle_24g"})
        state = _state(client)
        if state.get("fault") != "none" or state.get("connected") is not True or state.get("mode") != "dongle_24g":
            problems.append(
                f"recovery state fault={state.get('fault')!r} connected={state.get('connected')!r} mode={state.get('mode')!r}"
            )
        client.request({"cmd": "reset"})
        state = _state(client)
        if state.get("fault") != "none" or state.get("connected") is not True:
            problems.append("reset did not clear the fault")
    except (SimError, OSError) as exc:
        problems.append(str(exc))
    repro = None
    if problems:
        repro = scenario_document("repro-fault-recovery", [
            {"delay_ms": 1, "cmd": "fault", "args": {"type": "usbc_rumble_loop"}},
            {"delay_ms": 1, "cmd": "fault", "args": {"type": "disconnect"}},
            {"delay_ms": 1, "cmd": "fault", "args": {"type": "none"}},
            {"delay_ms": 1, "cmd": "mode", "args": {"mode": "dongle_24g"}},
            {"delay_ms": 1, "cmd": "state", "args": {}},
        ])
    return _result(
        "sim fault injection and recovery",
        "fail" if problems else "pass",
        "disconnect drops the link; usbc_rumble_loop latches; fault none + dongle_24g restores it"
        if not problems else "; ".join(problems),
        "Implement fault types none | usbc_rumble_loop | disconnect. "
        "`disconnect` sets connected=false. `fault none` followed by `mode dongle_24g` "
        "must restore connected=true and fault=none (the USB-C rumble-loop recovery path).",
        repro,
        started=started,
    )


# ---------------------------------------------------------------------------
# Scenarios
# ---------------------------------------------------------------------------

def validate_scenario(doc: dict, filename: str = "") -> list[str]:
    issues = []
    if not isinstance(doc, dict):
        return [f"{filename}: scenario root must be an object"]
    steps = doc.get("steps")
    if not isinstance(steps, list) or not steps:
        issues.append(f"{filename}: steps must be a non-empty array")
        return issues
    for index, step in enumerate(steps):
        where = f"{filename} step {index}"
        if not isinstance(step, dict):
            issues.append(f"{where}: not an object")
            continue
        cmd = step.get("cmd")
        if cmd not in COMMANDS:
            issues.append(f"{where}: cmd {cmd!r} is not one of {', '.join(COMMANDS)}")
        if "delay_ms" in step and not isinstance(step["delay_ms"], (int, float)):
            issues.append(f"{where}: delay_ms must be a number")
        if "args" in step and not isinstance(step["args"], dict):
            issues.append(f"{where}: args must be an object")
        notes = step.get("expected_notes", [])
        # Pane 2 stores a prose annotation in expected_notes. A list is an
        # optional MIDI/CC assertion (note or controller numbers).
        if not isinstance(notes, (list, str)):
            issues.append(f"{where}: expected_notes must be a string or an array")
    return issues


def load_scenarios(directory: str) -> list[tuple[str, dict]]:
    if not directory or not os.path.isdir(directory):
        return []
    found = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8") as handle:
            found.append((path, json.load(handle)))
    return found


def replay_scenarios(directory: str, client: Optional[SimClient] = None) -> list[OracleResult]:
    started = time.perf_counter()
    if not directory or not os.path.isdir(directory):
        return [_result(
            "scenarios",
            "skip",
            f"no scenario directory at {directory or '(unset)'}",
            "Pane 2 writes JSON scenarios under scenarios/. The loop replays every *.json it finds.",
            started=started,
        )]
    try:
        loaded = load_scenarios(directory)
    except json.JSONDecodeError as exc:
        return [_result("scenarios", "fail", f"invalid JSON: {exc}",
                        "Each scenarios/*.json file must be one JSON object with a steps array.",
                        started=started)]
    if not loaded:
        return [_result(
            "scenarios",
            "skip",
            f"{directory} has no JSON scenarios yet",
            "Add the six DJ scenarios (dj_mix_full, hotcue_clear_and_juggle, deck_reset_chord, "
            "m1_m2_paddles, usbc_fault_recovery, stress_1000hz_fuzz).",
            started=started,
        )]
    results = []
    for path, doc in loaded:
        base = os.path.basename(path)
        t0 = time.perf_counter()
        issues = validate_scenario(doc, base)
        if issues:
            results.append(_result(
                f"scenario:{base}",
                "fail",
                "; ".join(issues[:6]),
                "Use steps of {delay_ms, cmd, args, expected_notes}. "
                f"cmd is one of {', '.join(COMMANDS)}.",
                doc if isinstance(doc, dict) else None,
                started=t0,
            ))
            continue
        sim_problem = None
        if client is not None:
            try:
                client.request({"cmd": "reset"})
                for step in doc["steps"]:
                    reply = client.request(to_wire(step))
                    if reply.get("ok") is False and step["cmd"] not in ("remap", "mode", "layout", "fault", "turbo", "rgb"):
                        sim_problem = f"{step['cmd']} rejected: {reply.get('error')}"
                        break
                    state = unwrap_state(reply) or _state(client)
                    bad = axis_violations(state)
                    if bad:
                        sim_problem = "; ".join(bad)
                        break
                    delay = float(step.get("delay_ms") or 0)
                    if delay > 0 and step["cmd"] == "press":
                        time.sleep(min(delay, 50) / 1000.0)
            except (SimError, OSError, KeyError, TypeError, ValueError) as exc:
                sim_problem = str(exc)
        note_problem = _expected_notes_problem(doc)
        problems = [p for p in (sim_problem, note_problem) if p]
        results.append(_result(
            f"scenario:{base}",
            "fail" if problems else "pass",
            f"{len(doc['steps'])} steps" + ("" if not problems else " | " + "; ".join(problems)),
            "Replay the scenario against the socket and compare expected_notes with the v3.7 mapper. "
            "Axis values in telemetry must stay inside Hall bounds.",
            doc if problems else None,
            {"steps": len(doc["steps"]), "sim": client is not None},
            t0,
        ))
    return results


def _midi_expectations(step: dict) -> list[int]:
    raw = step.get("expected_notes")
    if not isinstance(raw, list):
        return []
    return [int(n) for n in raw]


def _expected_notes_problem(doc: dict) -> Optional[str]:
    """If a step lists numeric expected_notes, the spec mapper must emit them.

    String expected_notes are human annotations from the scenario author and
    are not MIDI assertions.
    """
    if not any(_midi_expectations(step) for step in doc.get("steps") or []):
        return None
    try:
        frames = pads_from_scenario(doc["steps"])
    except (TypeError, ValueError, KeyError) as exc:
        return f"could not fold steps into pad frames: {exc}"
    if not frames:
        return "expected_notes set but no set/press frames were produced"
    _mapper, events, _x = _play(frames)
    # Walk again step-by-step so each step's expected notes are local.
    mapper = SpecMapper()
    remap = {"m1": "dpad_left", "m2": "dpad_right"}
    cur = _neutral()
    missing = []
    for index, step in enumerate(doc["steps"]):
        cmd = step.get("cmd")
        args = step.get("args") or {}
        produced: list[dict] = []
        if cmd == "remap":
            remap["m1"] = step.get("m1", args.get("m1", remap["m1"]))
            remap["m2"] = step.get("m2", args.get("m2", remap["m2"]))
        elif cmd == "reset":
            mapper.reset()
            cur = _neutral()
        elif cmd == "set":
            buttons = args.get("buttons") or {}
            axes = args.get("axes") or {}
            for name, value in buttons.items():
                if hasattr(cur, name):
                    setattr(cur, name, bool(value))
            for src, value in axes.items():
                dest = {"lx": "leftx", "ly": "lefty", "rx": "rightx", "ry": "righty"}.get(src, src)
                if hasattr(cur, dest):
                    setattr(cur, dest, float(value))
            _apply_paddle(cur, buttons, remap)
            produced = mapper.update(cur.clone(), max(int(step.get("delay_ms") or 20), 1))
        elif cmd == "press":
            button = step.get("button", args.get("button"))
            down = cur.clone()
            if button and hasattr(down, button):
                setattr(down, button, True)
            _apply_paddle(down, {button: 1} if button else {}, remap)
            produced = mapper.update(down, 20)
            produced += mapper.update(cur.clone(), 20)
        wanted = _midi_expectations(step)
        have = {int(e["data1"]) for e in produced if e["type"] in ("note_on", "cc")}
        for note in wanted:
            if note not in have:
                missing.append(f"step {index} missing note/cc {note}")
    if missing:
        return "; ".join(missing[:6]) + f" (trace events {len(events)})"
    return None


# ---------------------------------------------------------------------------
# Adversarial generator + shrinker
# ---------------------------------------------------------------------------

def shrink_steps(steps: list[dict], fails: Callable[[list[dict]], bool]) -> list[dict]:
    """Delta-debug a command list down to a minimal failing scenario body."""
    current = list(steps)
    if not current or not fails(current):
        return current
    changed = True
    while changed and len(current) > 1:
        changed = False
        index = 0
        while index < len(current) and len(current) > 1:
            trial = current[:index] + current[index + 1:]
            if trial and fails(trial):
                current = trial
                changed = True
            else:
                index += 1
        if len(current) >= 4:
            mid = len(current) // 2
            left, right = current[:mid], current[mid:]
            if fails(left):
                current = left
                changed = True
            elif fails(right):
                current = right
                changed = True
    return current


def _random_step(rng: random.Random) -> dict:
    kind = rng.choice(("set", "set", "set", "press", "mode", "layout", "fault", "remap", "reset", "state"))
    delay = rng.choice((1, 1, 2, 5, 16))
    if kind == "set":
        buttons = {}
        if rng.random() < 0.8:
            for name in rng.sample(list(BUTTONS), rng.randint(0, 4)):
                buttons[name] = rng.choice((0, 1, 1))
        axes = {}
        for name in rng.sample(list(AXES), rng.randint(1, 6)):
            if rng.random() < 0.3:
                axes[name] = rng.choice((-2.5, 2.5, 9.0, -40.0, 1.5, -1.25))
            elif name in TRIGGER_AXES:
                axes[name] = round(rng.random(), 3)
            else:
                axes[name] = round(rng.uniform(-1.0, 1.0), 3)
        return {"delay_ms": delay, "cmd": "set", "args": {"buttons": buttons, "axes": axes}, "expected_notes": []}
    if kind == "press":
        return {"delay_ms": delay, "cmd": "press",
                "args": {"button": rng.choice(BUTTONS), "ms": rng.choice((1, 16, 40, 80))},
                "expected_notes": []}
    if kind == "mode":
        mode = rng.choice(MODES + ("carrier_pigeon",))
        return {"delay_ms": delay, "cmd": "mode", "args": {"mode": mode}, "expected_notes": []}
    if kind == "layout":
        layout = rng.choice(LAYOUTS + ("gamecube",))
        return {"delay_ms": delay, "cmd": "layout", "args": {"layout": layout}, "expected_notes": []}
    if kind == "fault":
        return {"delay_ms": delay, "cmd": "fault",
                "args": {"type": rng.choice(FAULTS)}, "expected_notes": []}
    if kind == "remap":
        target_m1 = rng.choice(BUTTONS + ("not_a_button",))
        target_m2 = rng.choice(BUTTONS)
        return {"delay_ms": delay, "cmd": "remap",
                "args": {"m1": target_m1, "m2": target_m2}, "expected_notes": []}
    return {"delay_ms": delay, "cmd": kind, "args": {}, "expected_notes": []}


def _sequence_fails_model(steps: list[dict]) -> bool:
    model = SimContractModel(clamp=True)
    try:
        for step in steps:
            try:
                model.apply(to_wire(step))
            except ValueError:
                pass
            if contract_violations(model.snapshot()):
                # snapshot() advances seq; violations are about the post-state.
                # A second snapshot is still a legal state. Check the view via a fresh read
                # by applying state.
                pass
            state = model.apply({"cmd": "state"})
            if contract_violations(state):
                return True
        return False
    finally:
        model.close()


def _sequence_fails_client(client: SimClient, steps: list[dict]) -> bool:
    try:
        client.request({"cmd": "reset"})
    except SimError:
        return True
    for step in steps:
        _try_cmd(client, to_wire(step))
        try:
            state = _state(client)
        except SimError:
            return True
        if contract_violations(state):
            return True
    return False


def _random_pad(rng: random.Random) -> Pad:
    pad = Pad()
    for name in ("a", "b", "x", "y", "lb", "rb", "start", "back", "l3", "r3",
                 "dpad_up", "dpad_down", "dpad_left", "dpad_right"):
        if rng.random() < 0.15:
            setattr(pad, name, True)
    pad.leftx = rng.choice((-1.0, -0.7, 0.0, 0.7, 1.0, 1.2))
    pad.lefty = rng.choice((-1.0, -0.8, 0.0, 0.8, 1.0))
    pad.rightx = rng.uniform(-1.0, 1.0)
    pad.righty = rng.uniform(-1.0, 1.0)
    pad.lt = rng.choice((0.0, 0.2, 1.0))
    pad.rt = rng.choice((0.0, 0.2, 1.0))
    return pad


def _dj_fuzz_once(rng: random.Random) -> tuple[bool, list[str], list[Pad]]:
    frames = [_random_pad(rng) for _ in range(rng.randint(12, 36))]
    frames.append(_neutral())
    frames.append(_neutral())
    _mapper, events, xframes = _play(frames, dt_ms=rng.choice((16, 20)))
    issues = stuck_note_issues(events)
    issues += x_load_violations(xframes)
    return (bool(issues), issues, frames)


def run_fuzz(rounds: int = 6, seed: Optional[int] = None, client: Optional[SimClient] = None) -> list[OracleResult]:
    rng = random.Random(0xE515 if seed is None else seed)
    started = time.perf_counter()
    reproducers = []
    failures = 0
    for index in range(max(0, rounds)):
        steps = [_random_step(rng) for _ in range(rng.randint(8, 22))]
        if client is not None:
            failed = _sequence_fails_client(client, steps)
            pred = lambda subset, c=client: _sequence_fails_client(c, subset)
        else:
            failed = _sequence_fails_model(steps)
            pred = _sequence_fails_model
        if failed:
            failures += 1
            shrunk = shrink_steps(steps, pred)
            reproducers.append(scenario_document(f"repro-fuzz-contract-{index + 1}", shrunk))
            break
    contract_result = _result(
        "fuzz: simulator contract",
        "fail" if failures else "pass",
        f"{rounds} adversarial rounds, {failures} contract violations"
        if rounds else "no rounds requested",
        "Clamp axes, keep hz at 1000, and only store known mode/layout/fault/remap values. "
        "The shrunk scenario is the minimal socket script that still violates the contract.",
        reproducers[0] if reproducers else None,
        {"rounds": rounds, "seed": seed},
        started,
    )

    started = time.perf_counter()
    dj_issues: list[str] = []
    dj_repro = None
    trials = max(8, rounds * 4)
    for _ in range(trials):
        failed, issues, frames = _dj_fuzz_once(rng)
        if failed:
            dj_issues = issues

            def pred_frames(subset_frames: list[Pad]) -> bool:
                if not subset_frames:
                    return False
                _m, ev, xf = _play(list(subset_frames) + [_neutral(), _neutral()])
                return bool(stuck_note_issues(ev) or x_load_violations(xf))

            # Shrink by converting to steps so the reproducer is scenario JSON,
            # then map the surviving frames back through the same predicate.
            surviving = list(frames)
            changed = True
            while changed and len(surviving) > 1:
                changed = False
                index = 0
                while index < len(surviving) and len(surviving) > 1:
                    trial = surviving[:index] + surviving[index + 1:]
                    if pred_frames(trial):
                        surviving = trial
                        changed = True
                    else:
                        index += 1
            dj_repro = scenario_from_pads("repro-fuzz-dj-invariant", surviving)
            break
    dj_result = _result(
        "fuzz: DJ invariant mash",
        "fail" if dj_issues else "pass",
        f"{trials} random pad traces left no stuck notes and no X-hold Track Load"
        if not dj_issues else "; ".join(dj_issues[:6]),
        "A random press/release mash plus a neutral tail must close every NoteOn. "
        "If X was used to emit note 48 or 49, the matching X release must not emit note 44 "
        "on channel 0 or 1.",
        dj_repro,
        {"trials": trials},
        started,
    )
    return [contract_result, dj_result]


# ---------------------------------------------------------------------------
# xbox-dj-midi verification suite
# ---------------------------------------------------------------------------

def resolve_xbox_bin(xbox_dir: str) -> str:
    env = os.environ.get("XBOX_DJ_BIN")
    candidates = [env, os.path.join(xbox_dir, "build", "xbox-dj-midi"),
                  os.path.expanduser("~/.local/bin/xbox-dj-midi")]
    for candidate in candidates:
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return os.path.join(xbox_dir, "build", "xbox-dj-midi")


def _xbox_subprocess_env(cmd: list[str]) -> dict[str, str]:
    """Copy the environment. A --sim-udp launch must not let SDL grab the sim pad.

    x15-sim's virtual Xbox pad is USB 045e:028e. Ignoring that id keeps
    --sim-udp as the only gamepad source.
    """
    env = os.environ.copy()
    if "--sim-udp" in cmd:
        env["SDL_GAMECONTROLLER_IGNORE_DEVICES"] = "0x045E/0x028E"
        env["SDL_HIDAPI_IGNORE_DEVICES"] = "0x045E/0x028E"
    return env


def _run(cmd: list[str], timeout: float, cwd: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, check=False,
        env=_xbox_subprocess_env(cmd),
    )


def run_xbox_suite(xbox_dir: str, skip_e2e: bool = False, self_test_delay_ms: int = 10) -> list[OracleResult]:
    results = []
    binary = resolve_xbox_bin(xbox_dir)
    build = os.path.join(xbox_dir, "build")
    t0 = time.perf_counter()
    if not os.path.isdir(build):
        results.append(_result(
            "xbox-dj-midi ctest", "fail", f"build dir missing: {build}",
            "Configure and build the sibling project: "
            f"cmake -S {xbox_dir} -B {build} && cmake --build {build}",
            started=t0,
        ))
    else:
        try:
            proc = _run(["ctest", "--test-dir", build, "--output-on-failure"], timeout=180)
        except (OSError, subprocess.TimeoutExpired) as exc:
            proc = None
            results.append(_result("xbox-dj-midi ctest", "fail", str(exc),
                                   "Install CTest and build tests so `ctest --test-dir build` runs.",
                                   started=t0))
        if proc is not None:
            tail = _tail(proc.stdout + "\n" + proc.stderr)
            ok = proc.returncode == 0
            results.append(_result(
                "xbox-dj-midi ctest",
                "pass" if ok else "fail",
                _interesting_line(proc.stdout, "tests passed", "Failed") or f"exit {proc.returncode}",
                "Fix the failing mapper assertion in tests/test_mapper.cpp. "
                "M1->Volume, the 6-knob reset (Gain preserved), hotcue clear, bumper scratch, "
                "and X-hold Load suppression live there.",
                evidence={"tail": tail, "exit": proc.returncode},
                started=t0,
            ))

    capture_events: list[dict] = []
    self_rows: list[dict] = []
    self_result, capture_events, self_rows, self_log = _run_self_test_capture(binary, self_test_delay_ms)
    results.append(self_result)
    results.append(_run_node_mapping(xbox_dir, capture_events))
    results.extend(_capture_invariants(capture_events, self_rows, self_log))
    if skip_e2e:
        results.append(_result("xbox-dj-midi verify_e2e.py", "skip", "--skip-e2e",
                               "Run scripts/verify_e2e.py for the full ctest + ALSA + mapping pass."))
    else:
        results.append(_run_verify_e2e(xbox_dir))
    return results


def _interesting_line(text: str, *needles: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if any(n in ln for n in needles)]
    return lines[-1] if lines else ""


def _tail(text: str, n: int = 30) -> str:
    lines = text.strip().splitlines()
    return "\n".join(lines[-n:])


def _run_self_test_capture(binary: str, delay_ms: int) -> tuple[OracleResult, list[dict], list[dict], str]:
    started = time.perf_counter()
    if not (os.path.isfile(binary) and os.access(binary, os.X_OK)):
        return (_result(
            "xbox-dj-midi --self-test + aseqdump",
            "fail",
            f"binary not executable: {binary}",
            "Build xbox-dj-midi so --self-test can open the ALSA port 'Xbox DJ MIDI'.",
            started=started,
        ), [], [], "")
    log_handle = tempfile.NamedTemporaryFile("w+", suffix=".selftest.log", delete=False)
    self_test_cmd = [binary, "--self-test", "--wait-subscriber-ms", "5000", "--delay-ms", str(delay_ms)]
    proc = subprocess.Popen(
        self_test_cmd,
        stdout=log_handle, stderr=subprocess.STDOUT, text=True,
        env=_xbox_subprocess_env(self_test_cmd),
    )
    port_up = False
    deadline = time.time() + 15
    while time.time() < deadline:
        if proc.poll() is not None:
            break
        try:
            listed = _run(["aconnect", "-l"], timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            listed = None
        if listed is not None and "Xbox DJ MIDI" in (listed.stdout or ""):
            port_up = True
            break
        time.sleep(0.2)
    if not port_up:
        if proc.poll() is None:
            proc.kill()
        proc.wait(timeout=5)
        log_handle.close()
        text = open(log_handle.name, encoding="utf-8", errors="replace").read()
        os.unlink(log_handle.name)
        return (_result(
            "xbox-dj-midi --self-test + aseqdump",
            "fail",
            "ALSA port 'Xbox DJ MIDI' did not appear",
            "Load snd-seq and confirm `aconnect -l` shows the port during --self-test. "
            "The self-test waits up to 5s for an aseqdump subscriber.",
            evidence={"log_tail": _tail(text)},
            started=started,
        ), [], parse_self_test_report(text), text)

    cap = subprocess.Popen(
        ["aseqdump", "-p", ALSA_PORT],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
    )
    time.sleep(0.7)
    try:
        proc.wait(timeout=180)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=5)
    time.sleep(0.5)
    cap.terminate()
    try:
        cap_out, _err = cap.communicate(timeout=10)
    except subprocess.TimeoutExpired:
        cap.kill()
        cap_out, _err = cap.communicate(timeout=5)
    log_handle.close()
    text = open(log_handle.name, encoding="utf-8", errors="replace").read()
    os.unlink(log_handle.name)
    events = parse_aseqdump(cap_out or "")
    rows = parse_self_test_report(text)
    passed = sum(1 for row in rows if row["ok"])
    summary = _interesting_line(ANSI_RE.sub("", text), "checks passed")
    problems = []
    if proc.returncode != 0:
        problems.append(f"--self-test exit {proc.returncode}")
    if not events:
        problems.append("aseqdump captured 0 events")
    if rows and passed != len(rows):
        failed_names = [row["name"] for row in rows if not row["ok"]]
        problems.append("failed rows: " + ", ".join(failed_names[:6]))
    detail = summary or f"exit {proc.returncode}, {len(events)} MIDI events, {passed}/{len(rows)} rows"
    if problems:
        detail = "; ".join(problems) + f" | {detail}"
    return (_result(
        "xbox-dj-midi --self-test + aseqdump",
        "fail" if problems else "pass",
        detail,
        "Run with a subscriber attached (`aseqdump -p 'Xbox DJ MIDI:Xbox DJ MIDI'`) before the "
        "5s wait expires. A failing CHECK row names the mapper rule to fix.",
        evidence={"events": len(events), "rows": len(rows), "exit": proc.returncode,
                  "log_tail": _tail(ANSI_RE.sub('', text))},
        started=started,
    ), events, rows, text)


def _run_node_mapping(xbox_dir: str, events: list[dict]) -> OracleResult:
    started = time.perf_counter()
    script = os.path.join(xbox_dir, "tests", "test_mixxx_mapping.mjs")
    if not os.path.isfile(script):
        return _result("node tests/test_mixxx_mapping.mjs", "fail", f"missing {script}",
                       "Restore tests/test_mixxx_mapping.mjs in xbox-dj-midi.", started=started)
    if not events:
        return _result(
            "node tests/test_mixxx_mapping.mjs", "fail", "no captured events to feed the mapping test",
            "Capture aseqdump output from --self-test first, then pass it as {\"events\": [...]} JSON.",
            started=started,
        )
    fd, path = tempfile.mkstemp(suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(events_to_capture_json(events), handle)
        try:
            proc = _run(["node", script, path], timeout=60)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _result("node tests/test_mixxx_mapping.mjs", "fail", str(exc),
                           "Install Node.js and rerun the mapping script on the captured events.",
                           started=started)
    finally:
        if os.path.exists(path):
            os.unlink(path)
    match = re.search(r"(\d+)/(\d+) checks passed", proc.stdout or "")
    passed = int(match.group(1)) if match else 0
    total = int(match.group(2)) if match else 0
    fails = [ln for ln in (proc.stdout or "").splitlines() if ln.startswith("FAIL")]
    ok = proc.returncode == 0 and total > 0 and passed == total
    return _result(
        "node tests/test_mixxx_mapping.mjs",
        "pass" if ok else "fail",
        f"{passed}/{total}" + (f", {len(fails)} FAIL rows" if fails else ""),
        "The Mixxx XML+JS preset must dispatch every captured NoteOn/NoteOff/CC, including "
        "cue/hotcue press+release, hotcue clear 51-54 and 61-64, scratch note 56, "
        "library notes 48-52 on channel 2, and the Volume CC. The script's own "
        "N/N line is the pass count (110 controls, 52 XboxDJ handlers).",
        evidence={"fails": fails[:8], "exit": proc.returncode, "tail": _tail(proc.stdout or "")},
        started=started,
    )


def _capture_invariants(events: list[dict], rows: list[dict], log: str) -> list[OracleResult]:
    """Score the capture invariants against the real ALSA capture and self-test rows."""
    results = []
    if not events and not rows:
        for name in (
            "capture: no stuck NoteOn",
            "capture: ultimate reset Volume 100",
            "capture: R3 hotcue clear 51-54 and 61-64",
            "capture: X-hold suppresses Track Load",
            "capture: M1 volume zone (self-test/ctest evidence)",
            "capture: bumper scratch note 56 / CC 11",
            "capture: 3-stage library and DeckPick load",
            "capture: LB+RB+RightStick dual-volume swap",
            "capture: X+B/X+A drop-cut combos",
            "capture: relative CC 10 tempo/rate + R3 reset",
        ):
            results.append(_result(name, "skip", "self-test capture unavailable",
                                   "Re-run --self-test with aseqdump attached."))
        return results

    issues = stuck_note_issues(events, notes=HOLDABLE_NOTES, channels=(0, 1)) if events else ["no events"]
    # Also require the self-test's own NoteOff-safety rows when the report parsed.
    noteoff_rows = _named_checks(rows, lambda name: "NoteOff" in name)
    bad_rows = [row["name"] for row in noteoff_rows if not row["ok"]]
    if bad_rows:
        issues.append("self-test NoteOff rows failed: " + ", ".join(bad_rows[:4]))
    results.append(_result(
        "capture: no stuck NoteOn",
        "fail" if issues else "pass",
        "cue/hotcue NoteOn balances to NoteOff across the ALSA capture"
        if not issues else "; ".join(issues[:6]),
        "Fix hold tracking so every Cue (37) and Hotcue (39-42, 57-60) NoteOn has a NoteOff "
        "on the original channel. Self-test rows containing 'NoteOff' must PASS.",
        evidence={"noteoff_rows": len(noteoff_rows)},
    ))

    bursts = find_ultimate_resets(events) if events else []
    p7c = _named_checks(rows, lambda name: name.startswith("P7c"))
    d2_sync = _named_checks(rows, lambda name: "Reset D2 syncOff" in name)
    problems = []
    if events and not any(
        b["channel"] == 0
        and b["values"].get(7) == 100
        and 1 not in b["values"]
        and 10 not in b["values"]
        and b.get("sync_off") is True
        for b in bursts
    ):
        problems.append("capture has no deck-1 5-CC reset burst (Volume 100, syncOff 65, no CC 1/10)")
    if events:
        sync_issues = stuck_note_issues(events, notes=(65,), channels=(0, 1))
        problems.extend(sync_issues)
        for ch in (0, 1):
            ons = sum(1 for e in events if e.get("type") == "note_on" and int(e["ch"]) == ch and int(e["data1"]) == 65)
            if ons < 1:
                problems.append(f"capture missing ch{ch} syncOff note 65")
    if p7c and any(not row["ok"] for row in p7c):
        problems.append("P7c self-test row failed")
    if not p7c and rows:
        problems.append("self-test report has no P7c ultimate-reset row")
    if d2_sync and any(not row["ok"] for row in d2_sync):
        problems.append("Reset D2 syncOff self-test row failed")
    if not d2_sync and rows:
        problems.append("self-test report has no Reset D2 syncOff row")
    results.append(_result(
        "capture: ultimate reset Volume 100 & syncOff 65",
        "fail" if problems else "pass",
        "ALSA capture contains the 5-CC burst (CC 7=100, no CC 1/10) with paired note 65 on ch0/ch1; P7c passed"
        if not problems else "; ".join(problems),
        "LB+RB+R3 must force-emit CC 2,3,4,5 = 64 and CC 7 = 100, then pulse note 65 (syncOff), "
        "without emitting Gain CC 1 or Rate CC 10. P7c and Reset D2 syncOff must PASS.",
        evidence={"bursts": len(bursts), "p7c": [row["line"] for row in p7c][:2]},
    ))

    hc_issues = hotcue_clear_issues(events, require_all=True) if events else ["no events"]
    p7b = _named_checks(rows, lambda name: "P7b" in name or "clear pulse" in name)
    if any(not row["ok"] for row in p7b):
        hc_issues.append("P7b clear-pulse row failed")
    results.append(_result(
        "capture: R3 hotcue clear 51-54 and 61-64",
        "fail" if hc_issues else "pass",
        "notes 51-54 and 61-64 are paired NoteOn/NoteOff pulses" if not hc_issues else "; ".join(hc_issues[:6]),
        "R3 on Hc1..Hc4 must emit notes 51..54, and R3 on Hc5..Hc8 must emit notes 61..64, "
        "each as NoteOn+NoteOff on the deck channel.",
        evidence={"p7b": [row["name"] for row in p7b]},
    ))

    load_rows = _named_checks(rows, lambda name: "no Load" in name or "loop sizing" in name)
    problems = []
    if not load_rows:
        problems.append("self-test report has no X-hold 'no Load' row")
    elif any(not row["ok"] for row in load_rows):
        problems.append("X-hold Load suppression row failed: " + ", ".join(
            row["name"] for row in load_rows if not row["ok"]))
    results.append(_result(
        "capture: X-hold suppresses Track Load",
        "fail" if problems else "pass",
        "P4X 'no Load' rows passed (note 44 is absent after loop resize)"
        if not problems else "; ".join(problems),
        "After X-hold emits loop double/halve (notes 48/49), releasing X must not emit "
        "Track Load note 44 on the deck channel. See the P4X checks in self_test.cpp.",
        evidence={"rows": [row["name"] for row in load_rows]},
    ))

    # M1 is enforced by ctest (test_zone_jumps), not by a dedicated self-test row.
    # The capture oracle records that the suite log did not contradict it.
    zone_fail = [row["name"] for row in rows if ("Vol" in row["name"] and not row["ok"])]
    results.append(_result(
        "capture: M1 volume zone (self-test/ctest evidence)",
        "fail" if zone_fail else "pass",
        "no failing Volume-focus rows in the self-test report; ctest covers M1->Vol directly"
        if not zone_fail else "failing volume rows: " + ", ".join(zone_fail[:4]),
        "D-pad Left (M1) must focus D1_VOL or D2_VOL. test_zone_jumps in test_mapper.cpp "
        "is the executable check; keep it green.",
        evidence={"log_present": bool(log)},
    ))

    scratch_rows = _named_checks(rows, lambda name: "scratch" in name.lower())
    scratch_issues = stuck_note_issues(events, notes=(56,), channels=(0, 1)) if events else ["no events"]
    cc11 = [e for e in events if e.get("type") == "cc" and int(e["data1"]) == 11] if events else []
    if not scratch_rows:
        scratch_issues.append("self-test report has no scratch row")
    elif any(not row["ok"] for row in scratch_rows):
        scratch_issues.append("scratch row failed: " + ", ".join(
            row["name"] for row in scratch_rows if not row["ok"]))
    if events and not any(int(e["data2"]) > 64 for e in cc11):
        scratch_issues.append("capture has no scratch CC 11 above 64")
    if events and not any(int(e["data2"]) < 64 for e in cc11):
        scratch_issues.append("capture has no scratch CC 11 below 64")
    results.append(_result(
        "capture: bumper scratch note 56 / CC 11",
        "fail" if scratch_issues else "pass",
        "Note 56 is paired and CC 11 moves both sides of 64; P13 scratch rows passed"
        if not scratch_issues else "; ".join(scratch_issues[:6]),
        "Hold LB or RB and spin a stick: NoteOn 56, CC 11 > 64 counter-clockwise, "
        "CC 11 < 64 clockwise, NoteOff 56 when the bumper releases. L3 and R3 do not scratch.",
        evidence={"rows": [row["name"] for row in scratch_rows], "cc11": [e["data2"] for e in cc11[:6]]},
    ))

    lib_rows = _named_checks(rows, lambda name: name.startswith("P13") and any(
        token in name.lower() for token in ("library", "sidebar", "deck pick", "tracks")
    ))
    lib_issues = []
    if not lib_rows:
        lib_issues.append("self-test report has no P13 library/sidebar/deck-pick rows")
    elif any(not row["ok"] for row in lib_rows):
        lib_issues.append("library row failed: " + ", ".join(
            row["name"] for row in lib_rows if not row["ok"]))
    if events:
        for note in (48, 49, 50, 51, 52):
            ons = sum(1 for e in events if e.get("type") == "note_on" and int(e["ch"]) == 2 and int(e["data1"]) == note)
            if ons < 1:
                lib_issues.append(f"capture missing ch2 library note {note}")
    else:
        lib_issues.append("no events")
    results.append(_result(
        "capture: 3-stage library and DeckPick load",
        "fail" if lib_issues else "pass",
        "P13 library rows passed and ch2 notes 48-52 are in the ALSA capture"
        if not lib_issues else "; ".join(lib_issues[:6]),
        "Start emits ch2 note 48 (focus tracks). B to Sidebar emits 49. Sidebar stick emits "
        "51 and 52. Sidebar A emits 50. DeckPick A loads note 44 on the chosen deck channel. "
        "Those P13 rows must PASS. Library notes are outside the P12 unique-pair window.",
        evidence={"rows": [row["name"] for row in lib_rows]},
    ))

    vs_rows = _named_checks(rows, lambda name: "vol swap" in name.lower())
    vs_issues = []
    if not vs_rows:
        vs_issues.append("self-test report has no v3.7 Vol Swap row")
    elif any(not row["ok"] for row in vs_rows):
        vs_issues.append("Vol Swap row failed: " + ", ".join(
            row["name"] for row in vs_rows if not row["ok"]))
    opp_cc7_pairs = 0
    if events:
        last_cc7: dict[int, int] = {}
        prev_cc7_ev: Optional[dict] = None
        for ev in events:
            if ev.get("type") == "cc" and int(ev["data1"]) == 7 and int(ev["ch"]) in (0, 1):
                ch = int(ev["ch"])
                val = int(ev["data2"])
                if prev_cc7_ev is not None and int(prev_cc7_ev["ch"]) != ch:
                    pch = int(prev_cc7_ev["ch"])
                    pold = prev_cc7_ev.get("_prev")
                    cold = last_cc7.get(ch)
                    if pold is not None and cold is not None:
                        if (int(prev_cc7_ev["data2"]) - pold) * (val - cold) < 0:
                            opp_cc7_pairs += 1
                annotated = dict(ev)
                annotated["_prev"] = last_cc7.get(ch)
                last_cc7[ch] = val
                prev_cc7_ev = annotated
            else:
                prev_cc7_ev = None
        if opp_cc7_pairs < 1:
            vs_issues.append("capture has no adjacent opposite-direction ch0/ch1 CC 7 pair")
    else:
        vs_issues.append("no events")
    results.append(_result(
        "capture: LB+RB+RightStick dual-volume swap",
        "fail" if vs_issues else "pass",
        f"Vol Swap row passed and capture shows {opp_cc7_pairs} opposite-direction ch0/ch1 CC 7 pair(s)"
        if not vs_issues else "; ".join(vs_issues[:6]),
        "Hold LB+RB and deflect Right Stick: ch0 CC 7 and ch1 CC 7 must move in opposite "
        "directions at 3x speed, with no mirror jump on bumper release.",
        evidence={"rows": [row["name"] for row in vs_rows], "opp_pairs": opp_cc7_pairs},
    ))

    dc_rows = _named_checks(rows, lambda name: "drop cut" in name.lower())
    dc_issues = stuck_note_issues(events, notes=(66, 67), channels=(0, 1)) if events else ["no events"]
    if len(dc_rows) < 4:
        dc_issues.append(f"expected 4 v3.7 Drop Cut rows, saw {len(dc_rows)}")
    elif any(not row["ok"] for row in dc_rows):
        dc_issues.append("Drop Cut row failed: " + ", ".join(
            row["name"] for row in dc_rows if not row["ok"]))
    if events:
        for ch in (0, 1):
            for note in (66, 67):
                matches = [
                    idx for idx, e in enumerate(events)
                    if e.get("type") == "note_on" and int(e["ch"]) == ch and int(e["data1"]) == note
                ]
                if not matches:
                    dc_issues.append(f"capture missing drop-cut ch{ch} note {note}")
                for idx in matches:
                    from_ch = 1 - ch
                    pre = events[max(0, idx - 3):idx]
                    has_cut = any(
                        e.get("type") == "cc" and int(e["ch"]) == from_ch
                        and int(e["data1"]) == 7 and int(e["data2"]) == 0
                        for e in pre
                    )
                    has_up = any(
                        e.get("type") == "cc" and int(e["ch"]) == ch
                        and int(e["data1"]) == 7 and int(e["data2"]) == 100
                        for e in pre
                    )
                    has_xf = any(
                        e.get("type") == "cc" and int(e["ch"]) == 2
                        and int(e["data1"]) == 8 and int(e["data2"]) == 64
                        for e in pre
                    )
                    if not (has_cut and has_up and has_xf):
                        dc_issues.append(f"drop-cut ch{ch} note {note} missing CC 7 0/100 or ch2 CC 8=64")
    results.append(_result(
        "capture: X+B/X+A drop-cut combos",
        "fail" if dc_issues else "pass",
        "all 4 Drop Cut rows passed; notes 66/67 paired on ch0/ch1 with CC 7 0/100 and ch2 CC 8=64"
        if not dc_issues else "; ".join(dc_issues[:6]),
        "Hold X then press B (note 66) or A (note 67): emit outgoing CC 7=0, incoming CC 7=100, "
        "ch2 CC 8=64, paired NoteOn+NoteOff on the incoming deck, and switch focus/active_deck.",
        evidence={"rows": [row["name"] for row in dc_rows]},
    ))

    rel_rows = _named_checks(rows, lambda name: "relative cc10" in name.lower())
    rel_issues = []
    if not rel_rows:
        rel_issues.append("self-test report has no v3.8 relative CC10 row")
    elif any(not row["ok"] for row in rel_rows):
        rel_issues.append("relative CC10 row failed: " + ", ".join(
            row["name"] for row in rel_rows if not row["ok"]))
    dup_rel = False
    has_rst64 = False
    if events:
        ch1_cc10 = [
            int(e["data2"]) for e in events
            if e.get("type") == "cc" and int(e["ch"]) == 1 and int(e["data1"]) == 10
        ]
        for i in range(1, len(ch1_cc10)):
            if ch1_cc10[i] < 64 and ch1_cc10[i] == ch1_cc10[i - 1]:
                dup_rel = True
                break
        has_rst64 = 64 in ch1_cc10
        if not dup_rel:
            rel_issues.append(f"capture ch1 CC 10 lacks repeated <64 relative ticks: {ch1_cc10[-12:]}")
        if not has_rst64:
            rel_issues.append("capture ch1 CC 10 lacks explicit R3 reset value 64")
    else:
        rel_issues.append("no events")
    results.append(_result(
        "capture: relative CC 10 tempo/rate + R3 reset",
        "fail" if rel_issues else "pass",
        "v3.8 relative CC10 row passed; capture shows repeated <64 ticks and explicit R3 reset 64"
        if not rel_issues else "; ".join(rel_issues[:6]),
        "On D1_RATE/D2_RATE, emit non-deduplicated relative CC 10 ticks (64 + delta, never 64) "
        "and emit CC 10 = 64 on R3 quick reset.",
        evidence={"rows": [row["name"] for row in rel_rows], "dup_lt64": dup_rel, "rst64": has_rst64},
    ))
    return results


def _run_verify_e2e(xbox_dir: str) -> OracleResult:
    started = time.perf_counter()
    script = os.path.join(xbox_dir, "scripts", "verify_e2e.py")
    if not os.path.isfile(script):
        return _result("xbox-dj-midi verify_e2e.py", "fail", f"missing {script}",
                       "Restore scripts/verify_e2e.py.", started=started)
    try:
        proc = _run(["python3", script], timeout=240, cwd=xbox_dir)
    except subprocess.TimeoutExpired:
        return _result("xbox-dj-midi verify_e2e.py", "fail", "timed out after 240s",
                       "verify_e2e.py runs ctest, --self-test, and the node mapping test. "
                       "A hang is usually aseqdump waiting on an ALSA port.",
                       started=started)
    text = (proc.stdout or "") + "\n" + (proc.stderr or "")
    summary = _interesting_line(text, "checks passed") or f"exit {proc.returncode}"
    # Device absence is a real oracle failure: the script requires a gamepad or the dongle.
    remediation = (
        "Open scripts/verify_e2e.py output. Unit failures belong in test_mapper.cpp; "
        "mapping failures belong in mixxx/Xbox_DJ_MIDI.midi.js; "
        "a missing gamepad/dongle fails '--check-device' until an XInput pad or 1a34:f517 dongle is present."
    )
    return _result(
        "xbox-dj-midi verify_e2e.py",
        "pass" if proc.returncode == 0 else "fail",
        summary,
        remediation,
        evidence={"exit": proc.returncode, "tail": _tail(text, 40)},
        started=started,
    )


# ---------------------------------------------------------------------------
# Self-check
# ---------------------------------------------------------------------------

def _assert_true(cond: bool, message: str, failures: list[str]) -> None:
    if cond:
        print(f"  [PASS] {message}")
    else:
        print(f"  [FAIL] {message}")
        failures.append(message)


def self_check() -> int:
    """Pure checks plus an in-process socket/UDP stand-in. No x15-sim required."""
    failures: list[str] = []
    print("== spec invariants ==")
    for result in run_spec_invariants():
        _assert_true(result.status == "pass", f"{result.name} :: {result.detail}", failures)

    print("== invariant checkers reject planted bugs ==")
    stuck = stuck_note_issues([
        {"type": "note_on", "ch": 0, "data1": 37, "data2": 127},
        {"type": "note_on", "ch": 0, "data1": 39, "data2": 127},
        {"type": "note_off", "ch": 0, "data1": 39, "data2": 0},
    ], notes=HOLDABLE_NOTES)
    _assert_true(any("37" in item for item in stuck), "stuck cue note 37 is detected", failures)
    good_reset = [
        {"type": "cc", "ch": 0, "data1": cc, "data2": val}
        for cc, val in DECK_RESET_CC.items()
    ] + [
        {"type": "note_on", "ch": 0, "data1": 65, "data2": 127},
        {"type": "note_off", "ch": 0, "data1": 65, "data2": 0},
    ]
    _assert_true(
        len(DECK_RESET_CC) == 5 and 1 not in DECK_RESET_CC and 10 not in DECK_RESET_CC,
        f"DECK_RESET_CC has 5 CCs excluding Gain (1) and Rate (10): {sorted(DECK_RESET_CC)}",
        failures,
    )
    _assert_true(len(NODES) == 45, f"45-node graph has {len(NODES)} nodes", failures)
    _assert_true(
        NODES["D1_PLAY"]["right"] == "D1_HC5" and NODES["D2_PLAY"]["right"] == "D2_HC5",
        "Play.right enters hotcue 5", failures)
    _assert_true(
        [NODES[f"D1_HC{i}"]["down"] for i in range(1, 5)] == [f"D1_HC{i}" for i in range(5, 9)],
        "D1 HC1..4.down is HC5..8", failures)
    _assert_true(
        NODES["D1_HC8"]["right"] == "D1_RATE" and NODES["D2_HC8"]["right"] == "D2_RATE",
        "HC8.right is Rate", failures)
    _assert_true(
        all(NODES[f"D1_HC{i}"]["note"] == i + 52 and NODES[f"D1_HC{i}"]["mirror"] == f"D2_HC{i}"
            for i in range(5, 9)),
        "HC5..8 notes are 57..60 and mirror across decks", failures)
    _assert_true(
        len(find_ultimate_resets(good_reset)) == 1,
        "5-CC burst with Volume 100 and syncOff note 65 matches",
        failures,
    )
    missing_vol = [dict(e, data2=64) if e["data1"] == 7 and e["type"] == "cc" else e for e in good_reset]
    _assert_true(find_ultimate_resets(missing_vol) == [], "Volume 64 is not a reset burst", failures)
    gain_burst = [{"type": "cc", "ch": 0, "data1": 1, "data2": 80}] + good_reset
    _assert_true(find_ultimate_resets(gain_burst) == [], "a burst containing Gain CC 1 is rejected", failures)
    rate_burst = [{"type": "cc", "ch": 0, "data1": 10, "data2": 64}] + good_reset
    _assert_true(find_ultimate_resets(rate_burst) == [], "a burst containing Rate CC 10 is rejected", failures)
    rate_mid_burst = good_reset[:2] + [{"type": "cc", "ch": 0, "data1": 10, "data2": 64}] + good_reset[2:]
    _assert_true(find_ultimate_resets(rate_mid_burst) == [], "a burst with mid-stream Rate CC 10 is rejected", failures)
    no_sync_off = [e for e in good_reset if e["type"] == "cc"]
    _assert_true(find_ultimate_resets(no_sync_off) == [], "a 5-CC burst without syncOff note 65 is rejected", failures)
    bad_x = [(False, True, []), (True, True, [
        {"type": "note_on", "ch": 0, "data1": 48, "data2": 127},
        {"type": "note_off", "ch": 0, "data1": 48, "data2": 0},
    ]), (True, False, [{"type": "note_on", "ch": 0, "data1": 44, "data2": 127}])]
    _assert_true(bool(x_load_violations(bad_x)), "X-hold Track Load note 44 is detected", failures)
    good_x = [(False, True, []), (True, True, [
        {"type": "note_on", "ch": 0, "data1": 48, "data2": 127},
        {"type": "note_off", "ch": 0, "data1": 48, "data2": 0},
    ]), (True, False, [])]
    _assert_true(not x_load_violations(good_x), "clean X-hold release passes", failures)
    # Library note 44 on channel 2 is not Track Load.
    lib = [(False, True, []), (True, True, [
        {"type": "note_on", "ch": 0, "data1": 49, "data2": 127},
        {"type": "note_off", "ch": 0, "data1": 49, "data2": 0},
    ]), (True, False, [
        {"type": "note_on", "ch": 2, "data1": 44, "data2": 127},
        {"type": "note_off", "ch": 2, "data1": 44, "data2": 0},
    ])]
    _assert_true(not x_load_violations(lib), "channel 2 note 44 is library browse, not Track Load", failures)
    lib_focus = [(True, True, [
        {"type": "note_on", "ch": 2, "data1": 48, "data2": 127},
        {"type": "note_off", "ch": 2, "data1": 48, "data2": 0},
    ]), (True, False, [{"type": "note_on", "ch": 0, "data1": 44, "data2": 127}])]
    _assert_true(not x_load_violations(lib_focus), "ch2 note 48 does not arm X-hold Track Load", failures)
    deck_pick = [(True, True, [
        {"type": "note_on", "ch": 0, "data1": 48, "data2": 127},
        {"type": "note_off", "ch": 0, "data1": 48, "data2": 0},
    ]), (True, False, [{"type": "note_on", "ch": 0, "data1": 44, "data2": 127, "x_load": False}])]
    _assert_true(
        not x_load_violations(deck_pick),
        "DeckPick A on an X-release frame is not an X Track Load",
        failures,
    )
    _assert_true(
        (LIB_OFF, LIB_SIDEBAR, LIB_TRACKS, LIB_DECKPICK) == (0, 1, 2, 3),
        "library stages are Off, Sidebar, Tracks, DeckPick",
        failures,
    )

    sample = "  0:1  Note on                0, note 51, velocity 127\n  0:1  Note off               0, note 51, velocity 0\n  0:1  Control change         0, controller 7, value 100\n"
    parsed = parse_aseqdump(sample)
    _assert_true(len(parsed) == 3 and parsed[2]["data1"] == 7 and parsed[2]["data2"] == 100,
                 "aseqdump parser reads notes and CC", failures)

    print("== shrinker ==")
    steps = [
        {"delay_ms": 1, "cmd": "state", "args": {}, "expected_notes": []},
        {"delay_ms": 1, "cmd": "set", "args": {"axes": {"lx": 0.1}}, "expected_notes": []},
        {"delay_ms": 1, "cmd": "fault", "args": {"type": "disconnect"}, "expected_notes": []},
        {"delay_ms": 1, "cmd": "mode", "args": {"mode": "bluetooth"}, "expected_notes": []},
        {"delay_ms": 1, "cmd": "set", "args": {"axes": {"lx": 4.0}}, "expected_notes": []},
        {"delay_ms": 1, "cmd": "reset", "args": {}, "expected_notes": []},
    ]

    def planted(subset: list[dict]) -> bool:
        has_fault = any(s["cmd"] == "fault" and (s.get("args") or {}).get("type") == "disconnect" for s in subset)
        has_axis = any(
            s["cmd"] == "set" and abs(float((s.get("args") or {}).get("axes", {}).get("lx", 0))) > 1
            for s in subset
        )
        return has_fault and has_axis

    shrunk = shrink_steps(steps, planted)
    doc = scenario_document("repro-planted", shrunk)
    raw = json.dumps(doc)
    _assert_true(planted(shrunk) and len(shrunk) == 2, f"shrunk to {len(shrunk)} steps", failures)
    _assert_true(doc["steps"][0]["cmd"] in ("fault", "set") and "expected_notes" in doc["steps"][0],
                 "reproducer is scenario JSON", failures)
    _assert_true(json.loads(raw)["name"] == "repro-planted", "reproducer round-trips JSON", failures)

    print("== fuzz on the contract model ==")
    fuzz = run_fuzz(rounds=3, seed=7, client=None)
    for result in fuzz:
        _assert_true(result.status == "pass", f"{result.name} :: {result.detail}", failures)

    print("== in-process simulator contract ==")
    tap = UdpTap(UDP_HOST, 0)
    path = f"/tmp/x15-loop-ok-{os.getpid()}.sock"
    stop = threading.Event()
    model = SimContractModel(clamp=True)
    thread = threading.Thread(target=serve_contract, args=(path, model, tap.port, stop), daemon=True)
    thread.start()
    time.sleep(0.05)
    try:
        live = run_sim_contract_checks(path, tap.port, require_udp=True, tap=tap)
        for result in live:
            _assert_true(result.status == "pass", f"{result.name} :: {result.detail}", failures)
    finally:
        stop.set()
        thread.join(timeout=2)
        tap.close()

    print("== broken clamp is caught and shrunk ==")
    tap_b = UdpTap(UDP_HOST, 0)
    path_b = f"/tmp/x15-loop-bad-{os.getpid()}.sock"
    stop_b = threading.Event()
    bad_model = SimContractModel(clamp=False)
    thread_b = threading.Thread(target=serve_contract, args=(path_b, bad_model, tap_b.port, stop_b), daemon=True)
    thread_b.start()
    time.sleep(0.05)
    try:
        broken = run_sim_contract_checks(path_b, tap_b.port, require_udp=True, tap=tap_b)
        hall = next(r for r in broken if r.name.startswith("sim 1000Hz"))
        _assert_true(hall.status == "fail", f"unclamped axes fail the hall oracle ({hall.detail})", failures)
        repro = hall.reproducer or {}
        repro_steps = repro.get("steps") or []
        _assert_true(
            repro_steps and any(
                abs(float((s.get("args") or {}).get("axes", {}).get("lx", 0))) > 1 for s in repro_steps
            ),
            f"hall reproducer keeps the out-of-range set ({len(repro_steps)} steps)",
            failures,
        )
        others = [r for r in broken if r is not hall]
        _assert_true(all(r.status == "pass" for r in others),
                     "remap, mode, fault, connect still pass on the unclamped stand-in", failures)
    finally:
        stop_b.set()
        thread_b.join(timeout=2)
        tap_b.close()

    print("== scenario schema ==")
    bad_doc = {"steps": [{"cmd": "explode", "delay_ms": "slow"}]}
    issues = validate_scenario(bad_doc, "bad.json")
    _assert_true(len(issues) >= 2, "bad scenario schema is rejected", failures)
    good_doc = {"name": "mini", "steps": [
        {"delay_ms": 20, "cmd": "set", "args": {"buttons": {"dpad_left": 1}, "axes": {"lx": 0}}, "expected_notes": []},
        {"delay_ms": 20, "cmd": "set", "args": {"buttons": {"dpad_left": 0}}, "expected_notes": []},
    ]}
    _assert_true(validate_scenario(good_doc, "good.json") == [], "good scenario schema passes", failures)
    prose = {"steps": [{"delay_ms": 1, "cmd": "state", "args": {}, "expected_notes": "Pose readback."}]}
    _assert_true(validate_scenario(prose, "prose.json") == [], "prose expected_notes are annotations", failures)
    repo_scenarios = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "scenarios")
    if os.path.isdir(repo_scenarios):
        for path, doc in load_scenarios(repo_scenarios):
            issues = validate_scenario(doc, os.path.basename(path))
            _assert_true(not issues, f"scenario {os.path.basename(path)} schema ({len(doc.get('steps') or [])} steps)", failures)

    print()
    if failures:
        print(f"{len(failures)} self-check failure(s)")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("self-check passed")
    return 0


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="X15 closed-loop oracles")
    parser.add_argument("--self-check", action="store_true", help="run in-process oracle unit checks")
    parser.add_argument("--xbox-dj-dir", default=XBOX_DJ_DEFAULT)
    parser.add_argument("--sock", default=SOCK_PATH)
    parser.add_argument("--skip-e2e", action="store_true")
    args = parser.parse_args(argv)
    if args.self_check:
        return self_check()
    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
