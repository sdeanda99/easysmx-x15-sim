#!/usr/bin/env python3
"""Validate and replay EasySMX X15 DJ scenarios.

A scenario is a JSON object with a ``steps`` array. Each step waits
``delay_ms``, then sends one wire command built from ``cmd`` plus ``args``.
``expected_notes`` records what the Spatial Console mapper should do with
that input; the player prints the note and leaves the judgement to the human
or to xbox-dj-midi.

    python3 ui/play_scenario.py --validate-all
    python3 ui/play_scenario.py --dry-run scenarios/dj_mix_full.json
    python3 ui/play_scenario.py scenarios/hotcue_clear_and_juggle.json
    python3 ui/play_scenario.py --self-check
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import x15_wire as wire


def _format_args(args: dict) -> str:
    """Compact a step for the dry-run log. Idle buttons and centered axes fold up."""
    if not args:
        return ""
    parts = []
    for key, value in args.items():
        if key == "buttons" and isinstance(value, dict):
            down = [name for name, flag in value.items() if flag]
            parts.append("buttons=" + ("+".join(down) if down else "up"))
        elif key == "axes" and isinstance(value, dict):
            moved = []
            for name, number in value.items():
                if isinstance(number, bool):
                    continue
                if isinstance(number, (int, float)) and float(number) == 0.0:
                    continue
                moved.append(f"{name}={number:g}" if isinstance(number, float) else f"{name}={number}")
            parts.append("axes=" + (",".join(moved) if moved else "center"))
        else:
            parts.append(f"{key}={value}")
    return " ".join(parts)


def describe_step(index: int, step: dict) -> list[str]:
    ident = step.get("id", "")
    label = f"{ident} " if ident else ""
    head = (
        f"  {index:03d}  +{step['delay_ms']} ms  {label}{step['cmd']}"
        f"  {_format_args(step.get('args') or {})}"
    )
    return [head.rstrip(), f"       {step['expected_notes']}"]


def validate_paths(paths: list[Path]) -> tuple[list[tuple[Path, dict]], list[str]]:
    loaded = []
    errors = []
    for path in paths:
        try:
            loaded.append((path, wire.load_scenario(path)))
        except wire.ContractError as exc:
            errors.append(str(exc))
    return loaded, errors


def print_validation(loaded: list[tuple[Path, dict]], errors: list[str]) -> int:
    for path, doc in loaded:
        print(f"OK  {path}  {doc['name']}  {len(doc['steps'])} steps")
    for item in errors:
        print(f"FAIL  {item}", file=sys.stderr)
    if errors:
        print(f"{len(loaded)} ok, {len(errors)} failed", file=sys.stderr)
        return 1
    print(f"{len(loaded)}/{len(loaded)} scenarios valid")
    return 0


def dry_run(loaded: list[tuple[Path, dict]]) -> int:
    for path, doc in loaded:
        print(f"{path}: {doc['name']} — {len(doc['steps'])} steps (dry-run, no socket)")
        print(f"  {doc['description']}")
        for index, step in enumerate(doc["steps"]):
            for line in describe_step(index, step):
                print(line)
        print()
    return 0


def replay(loaded: list[tuple[Path, dict]], sock_path: str, timeout: float) -> int:
    client = wire.WireClient(sock_path, timeout=timeout)
    try:
        for path, doc in loaded:
            print(f"{path}: {doc['name']} — {len(doc['steps'])} steps -> {sock_path}")
            start = time.monotonic()
            target = 0.0
            for index, step in enumerate(doc["steps"]):
                target += step["delay_ms"] / 1000.0
                wait = start + target - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                payload = wire.flatten_step(step["cmd"], step.get("args") or {})
                try:
                    reply = client.transact(payload)
                except wire.WireError as exc:
                    print(f"FAIL  step {index} {step.get('id', '')}: {exc}", file=sys.stderr)
                    return 1
                if reply.get("ok") is False or (isinstance(reply.get("error"), str) and reply["error"]):
                    print(
                        f"FAIL  step {index} {step.get('id', '')}: sim rejected {payload} -> {reply}",
                        file=sys.stderr,
                    )
                    return 1
                preview = _one_line(reply)
                print(f"  {index:03d}  {step['cmd']}" + (f" {step['id']}" if step.get('id') else "") + f"  -> {preview}")
            print(f"done {doc['name']}")
    finally:
        client.close()
    return 0


def _one_line(reply: dict) -> str:
    import json

    text = json.dumps(reply, separators=(",", ":"), ensure_ascii=True)
    if len(text) > 180:
        return text[:177] + "..."
    return text


def _notes(doc: dict) -> str:
    return "\n".join(step["expected_notes"] for step in doc["steps"])


def _require(errors: list[str], cond: bool, label: str) -> None:
    if not cond:
        errors.append(label)


def run_self_check() -> int:
    """Validator negatives, required coverage, and an offline dry-run of all six."""
    errors: list[str] = []
    try:
        paths = wire.scenario_paths()
    except wire.ContractError as exc:
        print(f"SELF-CHECK FAIL\n  {exc}", file=sys.stderr)
        return 1
    loaded, problems = validate_paths(paths)
    errors.extend(problems)
    by_name = {path.name: doc for path, doc in loaded}

    bad_cases = [
        ({}, "schema"),
        ({"schema": wire.SCHEMA, "name": "x", "description": "y", "steps": []}, "steps"),
        (
            {
                "schema": wire.SCHEMA,
                "name": "x",
                "description": "y",
                "steps": [
                    {
                        "delay_ms": -1,
                        "cmd": "state",
                        "args": {},
                        "expected_notes": "nope",
                    }
                ],
            },
            "delay",
        ),
        (
            {
                "schema": wire.SCHEMA,
                "name": "x",
                "description": "y",
                "steps": [
                    {
                        "delay_ms": 0,
                        "cmd": "set",
                        "args": {"axes": {"lx": 2}},
                        "expected_notes": "out of range",
                    }
                ],
            },
            "axis",
        ),
        (
            {
                "schema": wire.SCHEMA,
                "name": "x",
                "description": "y",
                "steps": [
                    {
                        "delay_ms": 0,
                        "cmd": "press",
                        "args": {"button": "logo"},
                        "expected_notes": "bad button",
                    }
                ],
            },
            "button",
        ),
        (
            {
                "schema": wire.SCHEMA,
                "name": "x",
                "description": "y",
                "steps": [
                    {
                        "delay_ms": 0,
                        "cmd": "fault",
                        "args": {"type": "explode"},
                        "expected_notes": "bad fault",
                    }
                ],
            },
            "fault",
        ),
        (
            {
                "schema": wire.SCHEMA,
                "name": "x",
                "description": "y",
                "steps": [
                    {
                        "delay_ms": 0,
                        "cmd": "state",
                        "args": {},
                        "expected_notes": "   ",
                    }
                ],
            },
            "notes",
        ),
    ]
    for doc, label in bad_cases:
        try:
            wire.validate_scenario(doc, label)
        except wire.ContractError:
            pass
        else:
            errors.append(f"invalid scenario {label} was accepted")

    required_bits = {
        "dj_mix_full.json": ("crossfader", "Filter", "HiEq", "Cue", "Play", "Load", "Deck 2"),
        "hotcue_clear_and_juggle.json": ("Hotcue 1", "CLR HC1", "CLR HC2", "CLR HC3", "CLR HC4"),
        "deck_reset_chord.json": ("HiEq", "MidEq", "LoEq", "Filter", "Gain", "Rate", "Vol", "LB+RB+R3"),
        "m1_m2_paddles.json": ("dpad_left", "Vol", "dpad_right", "Play"),
        "usbc_fault_recovery.json": ("usbc_rumble_loop", "dongle_24g"),
        "stress_1000hz_fuzz.json": ("1000 Hz", "LB+RB+R3"),
    }
    for name, needles in required_bits.items():
        doc = by_name.get(name)
        if doc is None:
            errors.append(f"missing loaded scenario {name}")
            continue
        blob = doc["description"] + "\n" + _notes(doc)
        for needle in needles:
            _require(errors, needle in blob, f"{name} notes mention {needle!r}")

    stress = by_name.get("stress_1000hz_fuzz.json")
    if stress is not None:
        delays = {step["delay_ms"] for step in stress["steps"]}
        _require(errors, delays == {1}, f"stress cadence is 1 ms, saw {sorted(delays)[:6]}")
        saw_reversal = False
        saw_chord = False
        prev_lx = None
        for step in stress["steps"]:
            axes = (step.get("args") or {}).get("axes") or {}
            buttons = (step.get("args") or {}).get("buttons") or {}
            if "lx" in axes and prev_lx is not None and axes["lx"] == -prev_lx and abs(axes["lx"]) >= 0.6:
                saw_reversal = True
            prev_lx = axes.get("lx", prev_lx)
            if buttons.get("lb") == 1 and buttons.get("rb") == 1 and buttons.get("r3") == 1:
                saw_chord = True
        _require(errors, saw_reversal, "stress reverses the left stick past the nav threshold")
        _require(errors, saw_chord, "stress holds the LB+RB+R3 chord")
        _require(errors, len(stress["steps"]) >= 80, "stress has a long frame run")

    # Every set that carries axes in the musical scenarios lists all six,
    # so a sim that replaces the axis block still has a defined stick pose.
    for name in (
        "dj_mix_full.json",
        "hotcue_clear_and_juggle.json",
        "deck_reset_chord.json",
        "m1_m2_paddles.json",
    ):
        doc = by_name.get(name)
        if doc is None:
            continue
        for index, step in enumerate(doc["steps"]):
            axes = (step.get("args") or {}).get("axes")
            if axes is None:
                continue
            missing = [axis for axis in wire.AXES if axis not in axes]
            _require(errors, not missing, f"{name} step {index} axes missing {missing}")

    if errors:
        print("SELF-CHECK FAIL", file=sys.stderr)
        for item in errors:
            print(f"  {item}", file=sys.stderr)
        return 1
    print("SELF-CHECK OK")
    print(f"  {len(loaded)} scenarios, negative cases rejected, story notes present")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate or replay EasySMX X15 scenario JSON.")
    parser.add_argument("files", nargs="*", help="scenario JSON paths")
    parser.add_argument("--dry-run", action="store_true", help="validate and print steps, do not connect")
    parser.add_argument(
        "--validate-all",
        action="store_true",
        help="validate every JSON file in scenarios/, including the six required DJ runs",
    )
    parser.add_argument("--self-check", action="store_true", help="validator and coverage checks, no socket")
    parser.add_argument("--scenarios", type=Path, default=wire.SCENARIOS_DIR, help="directory used by --validate-all")
    parser.add_argument("--sock", default=wire.SOCK_PATH, help="Unix command socket")
    parser.add_argument("--timeout", type=float, default=1.0, help="per-command reply timeout")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.self_check:
        code = run_self_check()
        if code != 0 or not (args.validate_all or args.files or args.dry_run):
            return code

    paths: list[Path] = []
    if args.validate_all or (args.self_check and not args.files):
        try:
            paths.extend(wire.scenario_paths(args.scenarios))
        except wire.ContractError as exc:
            print(f"FAIL  {exc}", file=sys.stderr)
            return 1
    for item in args.files:
        paths.append(Path(item))
    if not paths:
        build_parser().print_help()
        return 2

    # --self-check already validated the canonical directory. Re-validate when
    # the user also passed files or asked for a dry-run / replay.
    loaded, errors = validate_paths(paths)
    if args.dry_run or args.validate_all or args.self_check:
        if args.dry_run:
            if errors:
                print_validation(loaded, errors)
                return 1
            return dry_run(loaded)
        return print_validation(loaded, errors)
    if errors:
        print_validation(loaded, errors)
        return 1
    try:
        return replay(loaded, args.sock, args.timeout)
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
