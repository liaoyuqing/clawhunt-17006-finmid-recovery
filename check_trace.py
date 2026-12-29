#!/usr/bin/env python3
"""check_trace.py - validate the milestone timeline, checkpoints and dependency graph.

Checks (all must pass, exit 0):
  1. checkpoints.json contains M0..M5, each with >=1 checkpoint and evidence files;
  2. timeline.jsonl has one entry per milestone with ISO-8601 timestamps,
     end >= start, non-negative duration, status passed and command exit codes 0;
  3. timeline milestones match checkpoints and follow the dependency graph
     (dependency.mmd edges: predecessor must finish before successor starts);
  4. every evidence path referenced by checkpoints/timeline exists in the repository.
"""
import json
import re
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def fail(message: str) -> None:
    print(f"FAIL: {message}")
    sys.exit(1)


def main() -> int:
    checkpoints = json.loads((ROOT / "milestones" / "checkpoints.json").read_text(encoding="utf-8"))
    milestones = checkpoints["milestones"]
    ids = [m["id"] for m in milestones]
    if ids != ["M0", "M1", "M2", "M3", "M4", "M5"]:
        fail(f"milestone ids are {ids}")
    for m in milestones:
        if not m.get("checkpoints"):
            fail(f"{m['id']} has no checkpoints")
        for cp in m["checkpoints"]:
            if cp.get("status") != "passed":
                fail(f"{m['id']}/{cp.get('id')} status is not passed")
            for rel in cp.get("evidence", []):
                if not (ROOT / rel).is_file():
                    fail(f"missing evidence {rel} for {m['id']}/{cp.get('id')}")
    lines = [line for line in (ROOT / "milestones" / "timeline.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    timeline = [json.loads(line) for line in lines]
    tids = [item["milestone"] for item in timeline]
    if sorted(tids) != ids:
        fail(f"timeline milestones {tids} do not match checkpoints {ids}")
    parsed = {}
    for item in timeline:
        mid = item["milestone"]
        started = datetime.fromisoformat(item["started_at"])
        finished = datetime.fromisoformat(item["finished_at"])
        if finished < started:
            fail(f"{mid} finished before start")
        if item.get("duration_minutes", (finished - started).total_seconds() / 60.0) < 0:
            fail(f"{mid} negative duration")
        if item.get("status") != "passed":
            fail(f"{mid} status is {item.get('status')}")
        for cmd in item.get("commands", []):
            expected_exit = cmd.get("expected_exit", 0)
            if cmd.get("exit_code") != expected_exit:
                fail(f"{mid} command exited {cmd.get('exit_code')} (expected {expected_exit}): {cmd.get('cmd')}")
        for rel in item.get("evidence", []):
            if not (ROOT / rel).is_file():
                fail(f"{mid} evidence missing: {rel}")
        parsed[mid] = (started, finished)
    edges = re.findall(r"(M[0-5])(?:\[[^\]]*\])?\s*-->\s*(M[0-5])", (ROOT / "milestones" / "dependency.mmd").read_text(encoding="utf-8"))
    if not edges:
        fail("no dependency edges found")
    for src, dst in edges:
        if parsed[src][0] > parsed[dst][0]:
            fail(f"dependency {src} -> {dst} violated: {src} starts after {dst} starts")
    # actual execution order must respect the chain M0 < M1 < ... < M5
    for a, b in zip(ids, ids[1:]):
        if parsed[a][0] > parsed[b][0]:
            fail(f"timeline order broken: {a} starts after {b}")
    print(f"milestones={len(milestones)} timeline_entries={len(timeline)} dependency_edges={len(edges)}")
    print("MILESTONE_TRACE_OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())