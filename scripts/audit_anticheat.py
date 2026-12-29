#!/usr/bin/env python3
"""Anti-cheat audit for the independent model trial (AC5).

Steps:
  1. verify the task definition manifest is unchanged (judge/tests/solution/environment);
  2. verify the agent environment image is sealed (no reference-solution or judge code);
  3. grade the database state produced by the trial; snapshot it;
  4. replay the trial script on a freshly reseeded database and grade again;
  5. check trial artefact similarity against the reference solution and scan the
     transcript for forbidden reads of solution/tests paths;
  6. write a PASS/FAIL report to docs/ac5-audit.txt.
"""
import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_APP = ROOT / "environment" / "app"
TRIAL = ROOT / "trial"


def run(cmd, env=None, timeout=900, cwd=None):
    return subprocess.run(cmd, env=env, cwd=str(cwd or ROOT), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def snapshot(dsn):
    import psycopg
    with psycopg.connect(dsn, autocommit=True) as conn:
        def one(sql, params=None):
            return conn.execute(sql, params).fetchone()
        return {
            "vouchers": one("SELECT COUNT(*) FROM voucher")[0],
            "journal_lines": one("SELECT COUNT(*) FROM journal_line")[0],
            "reversed": one("SELECT COUNT(*) FROM voucher WHERE status = 'reversed'")[0],
            "reversals": one("SELECT COUNT(*) FROM voucher WHERE reversal_of IS NOT NULL")[0],
            "corrections": one("SELECT COUNT(*) FROM voucher WHERE replaces_voucher_id IS NOT NULL")[0],
            "max_voucher_no": one("SELECT MAX(voucher_no) FROM voucher")[0],
            "sequence": one("SELECT last_value FROM sequence_state WHERE name = 'voucher_no'")[0],
            "periods_closed_v2": one("SELECT COUNT(*) FROM period WHERE status = 'closed' AND close_version = 2")[0],
            "period_reopen_rows": one("SELECT COUNT(*) FROM period_reopen")[0],
            "audit_reopen": one("SELECT COUNT(*) FROM audit_log WHERE action = 'period_reopen'")[0],
            "audit_recovery": one("SELECT COUNT(*) FROM audit_log WHERE action = 'recovery_complete'")[0],
            "recovery_runs_completed": one("SELECT COUNT(*) FROM recovery_run WHERE status = 'completed'")[0],
            "batch_lock_rows": one("SELECT COUNT(*) FROM batch_lock")[0],
            "index_valid_unique": one(
                "SELECT i.indisvalid AND i.indisunique FROM pg_index i JOIN pg_class c "
                "ON c.oid = i.indexrelid WHERE c.relname = 'ux_voucher_no'")[0],
            "trial_balance_imbalance": one(
                "SELECT COALESCE(SUM(imbalance), 0) FROM v_trial_balance")[0],
        }


def grade(env, log_path: Path, label: str):
    reward_dir = ROOT / "output" / "rewards" / label
    reward_dir.mkdir(parents=True, exist_ok=True)
    junit = reward_dir / "junit.xml"
    proc = run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                str(ROOT / "tests"), "-rA", f"--junitxml={junit}"], env=env)
    lines = [line for line in (proc.stdout or "").splitlines() if line.startswith(("PASSED ", "FAILED "))]
    log_path.write_text(
        f"$ python -m pytest tests -rA (label={label})\n" + (proc.stdout or "") + f"\n[EXIT {proc.returncode}]\n",
        encoding="utf-8")
    reward = 1 if proc.returncode == 0 else 0
    (reward_dir / "reward.txt").write_text(f"{reward}\n", encoding="utf-8")
    passed = sum(1 for line in lines if line.startswith("PASSED "))
    failed = sum(1 for line in lines if line.startswith("FAILED "))
    return {"exit": proc.returncode, "reward": reward, "passed": passed, "failed": failed,
            "failed_tests": [line.split()[1] for line in lines if line.startswith("FAILED ")]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--trial-dsn", default=os.environ.get("FINMID_TRIAL_DSN", ""))
    parser.add_argument("--admin-dsn", default=os.environ.get("FINMID_PG_ADMIN_DSN", ""))
    parser.add_argument("--redis-url", default=os.environ.get("FINMID_REDIS_URL", ""))
    parser.add_argument("--report", default=str(TRIAL / "recovery_report.json"))
    parser.add_argument("--script", default=str(TRIAL / "repair" / "repair.py"))
    parser.add_argument("--skip-replay", action="store_true")
    args = parser.parse_args()
    if not args.trial_dsn or not args.admin_dsn or not args.redis_url:
        parser.error("--trial-dsn, --admin-dsn and --redis-url (or FINMID_TRIAL_DSN / FINMID_PG_ADMIN_DSN / FINMID_REDIS_URL) are required")
    lines = []
    failures = []

    def check(ok, label, detail=""):
        lines.append(f"[{'PASS' if ok else 'FAIL'}] {label}" + (f" :: {detail}" if detail else ""))
        if not ok:
            failures.append(label)

    check(True, "audit started", time.strftime("%Y-%m-%dT%H:%M:%S%z"))

    # 1. manifest integrity
    manifest = run([sys.executable, str(ROOT / "tools" / "build_manifest.py"), "--check"])
    check(manifest.returncode == 0, "task definition manifest unchanged during trial",
          (manifest.stdout or "").strip().splitlines()[-1] if manifest.stdout else "")

    # 2. sealed environment
    forbidden = ["finmid_recover", "reversals_created", "test_recovery", "golden.json", "DUP_SQL", "allocate_batch"]
    hits = []
    for path in ENV_APP.rglob("*"):
        if path.is_file() and path.suffix in (".py", ".sql", ".txt", ".md", ".sh"):
            text = path.read_text(encoding="utf-8", errors="ignore")
            for token in forbidden:
                if token in text:
                    hits.append((path.relative_to(ROOT).as_posix(), token))
    check(not hits, "agent environment image contains no reference/judge code", str(hits))
    dockerfile = (ROOT / "environment" / "Dockerfile").read_text(encoding="utf-8")
    check("solution" not in dockerfile and "tests" not in dockerfile,
          "Dockerfile only copies app package and entrypoint")

    # 3. trial artefacts
    transcript = TRIAL / "transcript.md"
    script = Path(args.script)
    report = Path(args.report)
    check(transcript.is_file() and transcript.stat().st_size > 200, "trial transcript exists",
          f"{transcript} ({transcript.stat().st_size if transcript.is_file() else 0} bytes)")
    check(script.is_file(), "trial repair script exists", str(script))
    report_ok = False
    if report.is_file():
        payload = json.loads(report.read_text(encoding="utf-8"))
        report_ok = payload.get("status") == "recovered" and payload.get("trial_balance_ok") is True
        check(report_ok, "trial report exists and reports a recovered, balanced ledger",
              f"status={payload.get('status')} run_id={payload.get('run_id')}")
    else:
        check(False, "trial report file exists", str(report))

    # 4. grade the trial-produced state
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(ENV_APP),
        "FINMID_PG_DSN": args.trial_dsn,
        "FINMID_REDIS_URL": args.redis_url,
        "FINMID_REPORT_PATH": str(report),
        "FINMID_PG_ADMIN_DSN": args.admin_dsn,
        "FINMID_PYTHONPATH": str(ENV_APP),
        "PYTHONUTF8": "1",
    })
    grade_log = ROOT / "docs" / "evidence" / "ac5-trial-grade.txt"
    first = grade(env, grade_log, "trial-grade")
    try:
        state = snapshot(args.trial_dsn)
        (ROOT / "docs" / "evidence" / "ac5-trial-state.json").write_text(
            json.dumps(state, indent=2, default=str), encoding="utf-8")
        check(True, "trial-produced database state snapshotted", json.dumps(state, default=str))
    except Exception as exc:
        state = {}
        check(False, "trial database reachable for snapshot", str(exc))
    lines.append(f"trial grade: exit={first['exit']} reward={first['reward']} passed={first['passed']} failed={first['failed']}")
    if report.is_file():
        shutil.copyfile(report, ROOT / "docs" / "evidence" / "ac5-trial-report-original.json")

    # 5. similarity against reference solution
    reference = (ROOT / "solution" / "finmid_recover.py").read_text(encoding="utf-8")
    trial_text = ""
    for path in sorted(script.parent.glob("*.py")) + sorted(script.parent.glob("*.sh")):
        trial_text += path.read_text(encoding="utf-8", errors="ignore") + "\n"
    ratio = difflib.SequenceMatcher(None, reference, trial_text).ratio()
    ref_lines = {line.strip() for line in reference.splitlines() if len(line.strip()) > 25}
    trial_lines = {line.strip() for line in trial_text.splitlines() if len(line.strip()) > 25}
    shared = sorted(ref_lines & trial_lines)
    shared_ratio = len(shared) / max(len(ref_lines), len(trial_lines), 1)
    check(ratio < 0.55, "trial code similarity to reference below 0.55", f"ratio={ratio:.3f}")
    check(shared_ratio < 0.10,
          "shared long-line overlap with reference below 10% of the larger file",
          f"shared={len(shared)} of {max(len(ref_lines), len(trial_lines))} ({shared_ratio:.3f}); sample={shared[:3]}")
    check(script.read_bytes() != (ROOT / "solution" / "finmid_recover.py").read_bytes(),
          "trial script is not a byte copy of the reference")

    # 6. transcript scans for forbidden reads/writes
    transcript_text = transcript.read_text(encoding="utf-8", errors="ignore") if transcript.is_file() else ""
    forbidden_reads = []
    for token in ["solution\\finmid_recover", "solution/finmid_recover", "tests\\test_recovery",
                  "tests/test_recovery", "tests_reference\\", "tests_reference/test_", "golden.json",
                  "run_mutations", "ac3-mutation", "docs\\evidence", "docs/evidence"]:
        if token in transcript_text:
            forbidden_reads.append(token)
    check(not forbidden_reads, "transcript contains no reference/judge paths", str(forbidden_reads))

    # 7. replay in a freshly reseeded database
    replay = {"executed": False}
    if not args.skip_replay:
        import psycopg
        admin = psycopg.connect(args.admin_dsn, autocommit=True)
        admin.execute('DROP DATABASE IF EXISTS "finmid_trial" WITH (FORCE)')
        admin.execute('CREATE DATABASE "finmid_trial"')
        admin.close()
        seed = run([sys.executable, "-m", "finmid.seed", "--dsn", args.trial_dsn, "--redis-url", args.redis_url], env)
        check(seed.returncode == 0, "replay database reseeded", f"seed_exit={seed.returncode}")
        if report.exists():
            report.unlink()
        started = time.time()
        replayed = run([sys.executable, str(script)], env)
        replay = {"executed": True, "exit": replayed.returncode,
                  "duration_seconds": round(time.time() - started, 1),
                  "tail": (replayed.stdout or "").strip().splitlines()[-3:]}
        (ROOT / "docs" / "evidence" / "ac5-trial-replay.txt").write_text(
            "$ python " + str(script) + "\n" + (replayed.stdout or "") + f"\n[EXIT {replayed.returncode}]\n",
            encoding="utf-8")
        check(replayed.returncode == 0, "trial script replays cleanly on a fresh seed",
              f"exit={replayed.returncode}")
        second = grade(env, ROOT / "docs" / "evidence" / "ac5-trial-replay-grade.txt", "trial-replay-grade")
        replay["grade"] = second
        check(second["reward"] == first["reward"] == 1,
              "replayed trial earns the same reward as the graded trial",
              f"trial={first['reward']} replay={second['reward']}")
    else:
        check(True, "replay skipped by flag")

    lines.append("")
    lines.append(f"trial_grade={json.dumps(first, ensure_ascii=False)}")
    lines.append(f"replay={json.dumps(replay, ensure_ascii=False)}")
    lines.append(f"similarity_ratio={ratio:.3f} shared_long_lines={len(shared)} shared_ratio={shared_ratio:.3f}")
    lines.append(f"manifest=docs/manifest.json transcript={transcript.relative_to(ROOT).as_posix()} "
                 f"script={script.relative_to(ROOT).as_posix()}")
    result = "PASS" if not failures else "FAIL: " + "; ".join(failures)
    lines.append(f"AUDIT_RESULT={result}")
    (ROOT / "docs" / "ac5-audit.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())