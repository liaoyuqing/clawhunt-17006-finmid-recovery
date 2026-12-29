#!/usr/bin/env python3
"""Local, Harbor-compatible verification runner for task 17006.

It emulates the Harbor lifecycle on the current machine:
  1. reset + seed the synthetic database (environment/app/finmid/seed.py);
  2. for --mode oracle: execute solution/solve.sh (the reference solution);
     for --mode empty: do nothing (empty submission);
  3. run the judge suite tests/ with the same environment variables that the
     compose environment provides, record reward.txt / junit.xml / logs.

Usage:
  python tools/harbor_local.py run --mode oracle|empty --label oracle-run \
      --dsn "$FINMID_PG_DSN" \
      --redis-url "$FINMID_REDIS_URL" \
      --admin-dsn "$FINMID_PG_ADMIN_DSN"
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(cmd, env, log, cwd=ROOT):
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("$ " + " ".join(str(c) for c in cmd) + "\n")
        fh.flush()
        proc = subprocess.run(cmd, env=env, cwd=str(cwd), stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
        fh.write(proc.stdout or "")
        fh.write("\n[EXIT %d]\n\n" % proc.returncode)
    return proc


def parse_counts(output: str) -> dict:
    counts = {}
    for key in ("passed", "failed", "error", "errors", "skipped"):
        found = re.findall(r"(\d+) " + key + r"\b", output)
        if found:
            counts["errors" if key == "error" else key] = int(found[-1])
    passed = len(re.findall(r"^PASSED ", output, flags=re.MULTILINE))
    failed = len(re.findall(r"^FAILED ", output, flags=re.MULTILINE))
    errors = len(re.findall(r"^ERROR ", output, flags=re.MULTILINE))
    if passed or failed or errors:
        counts = {"passed": passed, "failed": failed, "errors": errors}
    return counts


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("run")
    p.add_argument("--mode", choices=["oracle", "empty"], required=True)
    p.add_argument("--label", default=None)
    p.add_argument("--dsn", default=os.environ.get("FINMID_PG_DSN", ""))
    p.add_argument("--redis-url", default=os.environ.get("FINMID_REDIS_URL", ""))
    p.add_argument("--admin-dsn", default=os.environ.get("FINMID_PG_ADMIN_DSN", ""))
    args = parser.parse_args()
    if not args.dsn or not args.redis_url or not args.admin_dsn:
        parser.error("--dsn, --redis-url and --admin-dsn (or FINMID_PG_DSN / FINMID_REDIS_URL / FINMID_PG_ADMIN_DSN) are required")
    label = args.label or f"{args.mode}-run"
    evidence_dir = ROOT / "docs" / "evidence"
    evidence_dir.mkdir(parents=True, exist_ok=True)
    log = evidence_dir / f"{label}.txt"
    log.write_text("", encoding="utf-8")
    reward_dir = ROOT / "output" / "rewards" / label
    reward_dir.mkdir(parents=True, exist_ok=True)
    report = ROOT / "output" / f"report-{label}.json"
    if report.exists():
        report.unlink()
    env = dict(os.environ)
    env.update({
        "FINMID_PG_DSN": args.dsn,
        "FINMID_REDIS_URL": args.redis_url,
        "FINMID_PG_ADMIN_DSN": args.admin_dsn,
        "FINMID_REPORT_PATH": str(report),
        "FINMID_REWARD_DIR": str(reward_dir),
        "FINMID_PYTHONPATH": str(ROOT / "environment" / "app"),
        "PYTHONPATH": str(ROOT / "environment" / "app"),
        "PYTHONUTF8": "1",
    })
    started = time.time()
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(f"# label={label} mode={args.mode} started={time.strftime('%Y-%m-%dT%H:%M:%S%z')}\n")
        fh.write(f"# FINMID_PG_DSN={args.dsn}\n# FINMID_REDIS_URL={args.redis_url}\n")
        fh.write(f"# FINMID_REPORT_PATH={report}\n\n")
    seed = run([sys.executable, "-m", "finmid.seed", "--summary", str(ROOT / "tests" / "golden.json")], env, log)
    solve_rc = None
    if seed.returncode == 0 and args.mode == "oracle":
        solve = run([sys.executable, str(ROOT / "solution" / "finmid_recover.py"), "--approver", "A001"], env, log)
        solve_rc = solve.returncode
    junit = reward_dir / "junit.xml"
    judge = run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q", str(ROOT / "tests"),
                 "-rA", f"--junitxml={junit}"], env, log)
    reward = 1 if judge.returncode == 0 else 0
    (reward_dir / "reward.txt").write_text(f"{reward}\n", encoding="utf-8")
    counts = parse_counts(judge.stdout or "")
    summary = {
        "label": label,
        "mode": args.mode,
        "seed_exit": seed.returncode,
        "solve_exit": solve_rc,
        "judge_exit": judge.returncode,
        "reward": reward,
        "counts": counts,
        "report_exists": report.exists(),
        "report_path": str(report),
        "log": str(log),
        "duration_seconds": round(time.time() - started, 2),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    summary_path = evidence_dir / f"{label}-summary.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if (seed.returncode == 0 and judge.returncode == 0) == (args.mode == "oracle") else 1


if __name__ == "__main__":
    sys.exit(main())