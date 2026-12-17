#!/usr/bin/env python3
"""Recursive self-improvement closed-loop orchestrator.

Each iteration scores simulator contract oracles, scenario replays, adversarial
fuzz rounds, the v3.3 DJ invariants, and the xbox-dj-midi verification suite.
Writes reports/latest.json and reports/latest.md. Exits non-zero when any
oracle fails.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone

import oracles


LOOP_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_ROOT = os.path.dirname(LOOP_DIR)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def socket_up(path: str) -> bool:
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(0.3)
        sock.connect(path)
        sock.close()
        return True
    except OSError:
        return False


def start_sim(bin_path: str, sock_path: str, hz: int = 1000):
    """Start x15-sim --headless when the socket is down. Returns (proc, status)."""
    if not bin_path or not os.path.isfile(bin_path) or not os.access(bin_path, os.X_OK):
        return None, "missing"
    proc = subprocess.Popen(
        [bin_path, "--headless", "--hz", str(hz), "--socket", sock_path, "--no-uinput"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    deadline = time.time() + 5.0
    while time.time() < deadline:
        if proc.poll() is not None:
            out = ""
            if proc.stdout is not None:
                try:
                    out = proc.stdout.read() or ""
                except Exception:
                    out = ""
            return None, f"exited {proc.returncode}: {out[:400]}"
        if socket_up(sock_path):
            return proc, "started"
        time.sleep(0.1)
    return proc, "timeout"


def stop_sim(proc) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except OSError:
        proc.terminate()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        proc.wait(timeout=2)


def score_of(results: list) -> dict:
    passed = sum(1 for item in results if item.status == "pass")
    failed = sum(1 for item in results if item.status == "fail")
    skipped = sum(1 for item in results if item.status == "skip")
    decided = passed + failed
    percent = 100.0 if decided == 0 else round(100.0 * passed / decided, 2)
    return {
        "passed": passed,
        "failed": failed,
        "skipped": skipped,
        "total": len(results),
        "percent": percent,
        "ok": failed == 0,
    }


def run_iteration(iteration: int, args, client) -> list:
    results = []
    if args.dry_run_sim:
        results.append(oracles.OracleResult(
            name="sim contract (dry-run)",
            status="skip",
            detail="--dry-run-sim set; live socket and UDP oracles were not required",
            remediation="Drop --dry-run-sim once ./build/x15-sim is installed and rerun the loop.",
        ))
    else:
        results.extend(oracles.run_sim_contract_checks(
            args.socket, args.udp_port, require_udp=True,
        ))
    results.extend(oracles.run_spec_invariants())
    results.extend(oracles.replay_scenarios(args.scenarios_dir, client if not args.dry_run_sim else None))
    fuzz_client = None
    if client is not None and not args.dry_run_sim:
        fuzz_client = client
    seed = (args.seed if args.seed is not None else 0x15A11) + iteration
    results.extend(oracles.run_fuzz(rounds=args.fuzz_rounds, seed=seed, client=fuzz_client))
    if args.skip_xbox:
        results.append(oracles.OracleResult(
            name="xbox-dj-midi suite",
            status="skip",
            detail="--skip-xbox",
            remediation="Rerun without --skip-xbox to execute ctest, --self-test + aseqdump, "
                        "node tests/test_mixxx_mapping.mjs, and scripts/verify_e2e.py.",
        ))
    else:
        results.extend(oracles.run_xbox_suite(
            args.xbox_dj_dir, skip_e2e=args.skip_e2e, self_test_delay_ms=args.self_test_delay_ms,
        ))
    return results


def _md_escape(text: str) -> str:
    return (text or "").replace("\r", "")


def render_markdown(report: dict) -> str:
    score = report["score"]
    lines = [
        "# X15 closed-loop verification",
        "",
        f"Generated {report['generated_at']} from {report['iterations']} iteration(s).",
        "",
        f"Score **{score['percent']}%** — {score['passed']} passed, {score['failed']} failed, "
        f"{score['skipped']} skipped.",
        "",
        f"- Simulator: `{report['sim']['status']}` (`{report['sim']['bin']}`)",
        f"- Socket: `{report['sim']['socket']}`",
        f"- UDP telemetry: `{report['sim']['udp']}`",
        f"- xbox-dj-midi: `{report['xbox_dj_dir']}`",
        f"- Scenarios: `{report['scenarios_dir']}`",
        "",
    ]
    failures = report.get("remediations") or []
    if failures:
        lines.append("## Remediation")
        lines.append("")
        for item in failures:
            lines.append(f"### {item['oracle']}")
            lines.append("")
            lines.append(_md_escape(item["detail"]))
            lines.append("")
            lines.append(_md_escape(item["proposal"]))
            lines.append("")
            if item.get("reproducer"):
                lines.append("Minimal JSON scenario reproducer:")
                lines.append("")
                lines.append("```json")
                lines.append(json.dumps(item["reproducer"], indent=2))
                lines.append("```")
                lines.append("")
    else:
        lines.append("## Remediation")
        lines.append("")
        lines.append("No failed oracles. Nothing to change in the simulator or the DJ mapper.")
        lines.append("")
    lines.append("## Oracles")
    lines.append("")
    lines.append("| Status | Oracle | Detail |")
    lines.append("| --- | --- | --- |")
    for row in report["oracles"]:
        detail = (row.get("detail") or "").replace("|", "/").replace("\n", " ")
        if len(detail) > 180:
            detail = detail[:177] + "..."
        lines.append(f"| {row['status']} | {row['name']} | {detail} |")
    lines.append("")
    if report.get("iteration_scores"):
        lines.append("## Iteration scores")
        lines.append("")
        for row in report["iteration_scores"]:
            lines.append(
                f"- Iteration {row['iteration']}: {row['percent']}% "
                f"({row['passed']} pass / {row['failed']} fail / {row['skipped']} skip)"
            )
        lines.append("")
    return "\n".join(lines) + "\n"


def write_reports(report: dict, reports_dir: str) -> None:
    os.makedirs(reports_dir, exist_ok=True)
    json_path = os.path.join(reports_dir, "latest.json")
    md_path = os.path.join(reports_dir, "latest.md")
    with open(json_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    with open(md_path, "w", encoding="utf-8") as handle:
        handle.write(render_markdown(report))
    repro_dir = os.path.join(reports_dir, "reproducers")
    os.makedirs(repro_dir, exist_ok=True)
    for item in report.get("remediations") or []:
        repro = item.get("reproducer")
        if not repro:
            continue
        slug = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in item["oracle"])[:80]
        path = os.path.join(repro_dir, f"{slug}.json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(repro, handle, indent=2)
            handle.write("\n")


def build_report(args, sim_status: str, iterations: list[dict]) -> dict:
    last = iterations[-1]["oracles"] if iterations else []
    # Score the union of every iteration so a failure in an earlier pass still counts.
    flat = []
    for block in iterations:
        for row in block["oracles"]:
            flat.append(oracles.OracleResult(
                name=row["name"], status=row["status"], detail=row.get("detail") or "",
                remediation=row.get("remediation") or "", reproducer=row.get("reproducer"),
            ))
    score = score_of(flat) if flat else score_of([])
    # Prefer the last iteration's rows for the human table, but remediations from all.
    remediations = []
    seen = set()
    for block in iterations:
        for row in block["oracles"]:
            if row["status"] != "fail":
                continue
            key = (row["name"], row.get("detail"))
            if key in seen:
                continue
            seen.add(key)
            remediations.append({
                "oracle": row["name"],
                "detail": row.get("detail") or "",
                "proposal": row.get("remediation") or "",
                "reproducer": row.get("reproducer"),
            })
    return {
        "harness": "x15-closed-loop",
        "generated_at": _now(),
        "iterations": len(iterations),
        "ok": score["ok"],
        "score": score,
        "sim": {
            "bin": args.sim_bin,
            "socket": args.socket,
            "udp": f"{oracles.UDP_HOST}:{args.udp_port}",
            "dry_run": bool(args.dry_run_sim),
            "status": sim_status,
        },
        "xbox_dj_dir": args.xbox_dj_dir,
        "scenarios_dir": args.scenarios_dir,
        "fuzz_rounds": args.fuzz_rounds,
        "oracles": last,
        "remediations": remediations,
        "iteration_scores": [
            {"iteration": block["iteration"], **block["score"]} for block in iterations
        ],
        "history": [
            {"iteration": block["iteration"], "score": block["score"], "oracles": block["oracles"]}
            for block in iterations
        ],
    }


def execute(args) -> int:
    if args.iterations < 1:
        print("--iterations must be >= 1", file=sys.stderr)
        return 2
    os.makedirs(args.reports_dir, exist_ok=True)
    sim_proc = None
    sim_status = "dry-run" if args.dry_run_sim else "not-started"
    started_by_us = False
    try:
        if not args.dry_run_sim:
            if socket_up(args.socket):
                sim_status = "already-running"
            else:
                sim_proc, sim_status = start_sim(args.sim_bin, args.socket, hz=1000)
                started_by_us = sim_proc is not None and sim_status == "started"
                if sim_status != "started" and not socket_up(args.socket):
                    sim_status = sim_status or "unavailable"
        history = []
        for index in range(1, args.iterations + 1):
            print(f"== iteration {index}/{args.iterations} ==")
            client = None
            if not args.dry_run_sim and socket_up(args.socket):
                client = oracles.SimClient(args.socket, timeout=5.0)
                try:
                    client.connect()
                except OSError as exc:
                    print(f"  socket connect failed: {exc}")
                    client = None
            t0 = time.perf_counter()
            results = run_iteration(index, args, client)
            if client is not None:
                client.close()
            elapsed = int((time.perf_counter() - t0) * 1000)
            scored = score_of(results)
            print(f"  {scored['percent']}%  pass={scored['passed']} fail={scored['failed']} "
                  f"skip={scored['skipped']}  ({elapsed} ms)")
            for item in results:
                if item.status == "fail":
                    print(f"  FAIL {item.name}: {item.detail}")
            history.append({
                "iteration": index,
                "score": scored,
                "elapsed_ms": elapsed,
                "oracles": [item.to_dict() for item in results],
            })
        report = build_report(args, sim_status, history)
        write_reports(report, args.reports_dir)
        print(f"wrote {os.path.join(args.reports_dir, 'latest.json')}")
        print(f"wrote {os.path.join(args.reports_dir, 'latest.md')}")
        return 0 if report["ok"] else 1
    finally:
        if started_by_us:
            stop_sim(sim_proc)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the X15 recursive self-improvement verification loop",
    )
    parser.add_argument("--iterations", type=int, default=1, help="closed-loop iterations (default 1)")
    parser.add_argument("--xbox-dj-dir", default=oracles.XBOX_DJ_DEFAULT,
                        help="sibling xbox-dj-midi checkout")
    parser.add_argument("--sim-bin", default=os.path.join(REPO_ROOT, "build", "x15-sim"),
                        help="path to x15-sim (default ./build/x15-sim)")
    parser.add_argument("--dry-run-sim", action="store_true",
                        help="do not start or require x15-sim; still run DJ oracles and xbox-dj-midi")
    parser.add_argument("--socket", default=oracles.SOCK_PATH, help="simulator unix socket")
    parser.add_argument("--udp-port", type=int, default=oracles.UDP_PORT, help="telemetry UDP port")
    parser.add_argument("--scenarios-dir", default=os.path.join(REPO_ROOT, "scenarios"))
    parser.add_argument("--reports-dir", default=os.path.join(REPO_ROOT, "reports"))
    parser.add_argument("--fuzz-rounds", type=int, default=6, help="adversarial sequences per iteration")
    parser.add_argument("--seed", type=int, default=None, help="fuzz seed (default 0x15A11)")
    parser.add_argument("--skip-xbox", action="store_true",
                        help="skip ctest / self-test / node / verify_e2e")
    parser.add_argument("--skip-e2e", action="store_true",
                        help="skip scripts/verify_e2e.py (ctest, self-test, and node still run)")
    parser.add_argument("--self-test-delay-ms", type=int, default=10,
                        help="inter-event delay passed to xbox-dj-midi --self-test")
    parser.add_argument("--self-check", action="store_true",
                        help="run in-process oracle unit checks and exit")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.self_check:
        return oracles.self_check()
    return execute(args)


if __name__ == "__main__":
    raise SystemExit(main())
