#!/usr/bin/env python3
"""Mutation-test the judge suite with non-equivalent mutants of the reference solution.

For every mutant the runner: resets and reseeds the synthetic database, runs the
mutated recovery script, then executes the judge suite (tests/). If the judge
survives, the reference-behaviour suite (tests_reference) is executed to see
whether the operational guarantees kill the mutant. Results are appended to
docs/ac3-mutation.jsonl.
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
SOLUTION = ROOT / "solution" / "finmid_recover.py"
MUTANT_DIR = ROOT / "output" / "mutants"

MUTANTS = [
    {
        "id": "M01", "category": "coverage", "name": "skip duplicate detection entirely",
        "hypothesis": "Without reversing the 12,600 duplicates the ledger keeps double postings; judge detects duplicate status/link/net balance/report counts.",
        "edits": [
            ("        dup_ids = [row[0] for row in conn.execute(DUP_SQL).fetchall()]\n",
             "        dup_ids = []\n"),
        ],
    },
    {
        "id": "M02", "category": "scope", "name": "reverse duplicates of 2026-12 only",
        "hypothesis": "An incomplete scope (one period) leaves 35 periods duplicated; judge checks all 12,600 duplicates.",
        "edits": [
            (" WHERE v.status = 'posted'\n   AND v.reversal_of IS NULL\n   AND v.replaces_voucher_id IS NULL\n   AND EXISTS (\n",
             " WHERE v.status = 'posted'\n   AND v.period_code = '2026-12'\n   AND v.reversal_of IS NULL\n   AND v.replaces_voucher_id IS NULL\n   AND EXISTS (\n"),
        ],
    },
    {
        "id": "M03", "category": "coverage", "name": "skip FX restatement",
        "hypothesis": "Leaving 326 December originals booked at the non-effective rate breaks the effective-rate oracle and correction links.",
        "edits": [
            ("        fx_ids = [row[0] for row in conn.execute(FX_SQL).fetchall()]\n",
             "        fx_ids = []\n"),
        ],
    },
    {
        "id": "M04", "category": "fx-semantics", "name": "correction picks latest rate version, ignoring effective date",
        "hypothesis": "Re-posting with the pre-loaded v2 rate (effective 2027-01-01) fails the effective-rate expectation on 2026-12.",
        "edits": [
            ("             AND p.period_end >= f.effective_from ", "             AND TRUE "),
        ],
    },
    {
        "id": "M05", "category": "amounts", "name": "reversal mirrors amount_orig instead of amount_base",
        "hypothesis": "Reversals no longer negate the booked base amount for non-CNY vouchers; net balance and exact-reversal checks fail.",
        "edits": [
            ("v.amount_orig, v.rate, v.amount_base, %s, 'posted', v.voucher_id, %s ",
             "v.amount_orig, v.rate, v.amount_orig, %s, 'posted', v.voucher_id, %s "),
        ],
    },
    {
        "id": "M06", "category": "amounts", "name": "correction base equals un-converted amount_orig",
        "hypothesis": "Corrections ignore the FX rate; effective-rate oracle and correction amount checks fail.",
        "edits": [
            ("round(v.amount_orig * f.rate, 2) AS new_base,", "round(v.amount_orig, 2) AS new_base,"),
        ],
    },
    {
        "id": "M07", "category": "traceability", "name": "correction voucher lacks replaces_voucher_id link",
        "hypothesis": "Balances may still be right but restatement traceability is lost; judge requires the link.",
        "edits": [
            ("amount_orig, new_rate, new_base, %s, 'posted', src_id, %s ",
             "amount_orig, new_rate, new_base, %s, 'posted', NULL, %s "),
        ],
    },
    {
        "id": "M08", "category": "state", "name": "reversed vouchers keep status posted",
        "hypothesis": "Without marking originals/duplicates reversed, the audit state contradicts the reversal vouchers.",
        "edits": [
            ("    conn.execute(\"UPDATE voucher SET status = 'reversed' WHERE voucher_id IN (SELECT src_id FROM work_src)\")",
             "    conn.execute(\"SELECT 1\")"),
        ],
    },
    {
        "id": "M09", "category": "posting", "name": "reversal vouchers created without journal lines",
        "hypothesis": "Reversal headers without mirroring lines leave double postings and unbalanced vouchers; many judge checks fail.",
        "edits": [
            ("    post_reversal_lines(conn)\n", "    pass\n"),
        ],
    },
    {
        "id": "M10", "category": "sequence", "name": "skip sequence repair before allocating new numbers",
        "hypothesis": "New vouchers reuse 18401+ numbers that already exist, so the unique index rebuild fails and the transaction aborts.",
        "edits": [
            ("def repair_sequence(conn) -> None:\n    conn.execute(\n        \"UPDATE sequence_state SET last_value = GREATEST(last_value, \"\n        \"(SELECT COALESCE(MAX(voucher_no), 0) FROM voucher)) WHERE name = 'voucher_no'\"\n    )\n",
             "def repair_sequence(conn) -> None:\n    return\n"),
        ],
    },
    {
        "id": "M10b", "category": "sequence", "name": "sequence repaired one position too high",
        "hypothesis": "Sequence is repaired to max+1, so allocation starts at max+2 and leaves a permanent gap in voucher_no; the contiguous-numbering judge test detects it.",
        "edits": [
            ("\"(SELECT COALESCE(MAX(voucher_no), 0) FROM voucher)) WHERE name = 'voucher_no'\"",
             "\"(SELECT COALESCE(MAX(voucher_no), 0) + 1 FROM voucher)) WHERE name = 'voucher_no'\""),
        ],
    },
    {
        "id": "M11", "category": "index", "name": "leave the invalid unique index untouched",
        "hypothesis": "The catalog still flags ux_voucher_no invalid; judge checks indisvalid/indisunique.",
        "edits": [
            ("        index_rebuilt = repair_unique_index(conn)\n", "        index_rebuilt = False\n"),
        ],
    },
    {
        "id": "M12", "category": "index", "name": "rebuild ux_voucher_no as a non-unique index",
        "hypothesis": "A valid but non-unique index does not reject duplicate voucher numbers; judge checks indisunique and enforcement.",
        "edits": [
            ("\"CREATE UNIQUE INDEX ux_voucher_no ON voucher (voucher_no)\"", "\"CREATE INDEX ux_voucher_no ON voucher (voucher_no)\""),
        ],
    },
    {
        "id": "M13", "category": "approval", "name": "skip approved reopen of affected periods",
        "hypothesis": "No period_reopen approval record and no reclose (status stays closed with close_version 1); judge checks R4/R5.",
        "edits": [
            ("        reopened_now = reopen_affected_periods(conn, periods, args.approver, args.actor)\n", "        reopened_now = 0\n"),
        ],
    },
    {
        "id": "M14", "category": "approval", "name": "skip reclose after repair",
        "hypothesis": "Periods stay reopened so the end state violates the closed/close_version 2 requirement.",
        "edits": [
            ("        reclosed_now = reclose_affected_periods(conn, periods, args.actor)\n", "        reclosed_now = 0\n"),
        ],
    },
    {
        "id": "M15", "category": "balances", "name": "skip account_balance rebuild",
        "hypothesis": "Stale pre-December balances remain and diverge from journal lines; judge compares both.",
        "edits": [
            ("        rebuild_balances(conn)\n", "        pass\n"),
        ],
    },
    {
        "id": "M16", "category": "locks", "name": "do not clear stale batch locks",
        "hypothesis": "batch_lock rows and Redis lock keys survive; judge checks pg and redis lock cleanup.",
        "edits": [
            ("        active, cleared = clear_stale_locks(conn, r, utcnow())\n", "        active, cleared = [], []\n"),
        ],
    },
    {
        "id": "M17", "category": "audit", "name": "omit recovery_complete audit event",
        "hypothesis": "audit trail loses the recovery completion row; judge counts audit actions.",
        "edits": [
            ("        conn.execute(\n            \"INSERT INTO audit_log (created_at, actor, action, period_code, entity, detail) \"\n            \"VALUES (%s, %s, 'recovery_complete', NULL, %s, %s::jsonb)\",\n            (utcnow(), args.actor, INCIDENT_KEY, report_json),\n        )\n",
             "        pass\n"),
        ],
    },
    {
        "id": "M18", "category": "report", "name": "report under-counts reversed duplicates by one",
        "hypothesis": "The database is recovered but the report no longer matches the ledger; judge compares report numbers to golden totals.",
        "edits": [
            ("            \"duplicates_reversed\": len(dup_ids),", "            \"duplicates_reversed\": max(len(dup_ids) - 1, 0),"),
        ],
    },
    {
        "id": "M19", "category": "report", "name": "do not write the report file",
        "hypothesis": "Missing JSON report; judge requires the file at FINMID_REPORT_PATH.",
        "edits": [
            ("        write_report(args.report, report)\n", "        pass\n"),
        ],
    },
    {
        "id": "R01", "category": "concurrency", "name": "no distributed lease and no advisory lock",
        "hypothesis": "Two concurrent runs can both apply the repair (or the loser no longer exits 3); killed by reference concurrency test.",
        "edits": [
            ("    return bool(r.set(LEASE_KEY, token, nx=True, ex=LEASE_TTL))", "    r.set(LEASE_KEY, token, ex=LEASE_TTL)\n    return True"),
            ("    return bool(conn.execute(ADVISORY_LOCK_SQL).fetchone()[0])", "    return True"),
        ],
    },
    {
        "id": "R02", "category": "locks", "name": "steal active batch locks regardless of heartbeat",
        "hypothesis": "A live lock is treated as stale and deleted; killed by reference active-lock test (expects exit 3 and no changes).",
        "edits": [
            ("        if heartbeat_at is not None and heartbeat_at.timestamp() >= stale_before:\n            active.append(lock_name)\n            continue\n",
             "        if False:\n            pass\n"),
        ],
    },
    {
        "id": "R03", "category": "locks", "name": "never release the distributed lease",
        "hypothesis": "The lease key survives after success; judge and reference both expect finmid:lease:recovery:2026-12 to be absent.",
        "edits": [
            ("        if lease_acquired:\n            release_lease(r, token)\n", "        if lease_acquired:\n            pass\n"),
        ],
    },
    {
        "id": "R04", "category": "idempotency", "name": "duplicate detection also matches reversal vouchers",
        "hypothesis": "A second run treats the reversal vouchers as duplicates and reverses them again; killed by reference idempotency test.",
        "edits": [
            ("-- candidates: earlier posting exists for the same source line\nSELECT v.voucher_id\n  FROM voucher v\n WHERE v.status = 'posted'\n   AND v.reversal_of IS NULL\n   AND v.replaces_voucher_id IS NULL\n   AND EXISTS (\n",
             "-- candidates: earlier posting exists for the same source line\nSELECT v.voucher_id\n  FROM voucher v\n WHERE v.status = 'posted'\n   AND v.replaces_voucher_id IS NULL\n   AND EXISTS (\n"),
        ],
    },
]


def run(cmd, env, timeout=600):
    return subprocess.run(cmd, env=env, cwd=str(ROOT), stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def failed_tests(output: str) -> list:
    return sorted(set(re.findall(r"^FAILED (\S+)", output, flags=re.MULTILINE)))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ids", default=None, help="comma separated mutant ids")
    parser.add_argument("--dsn", default=os.environ.get("FINMID_PG_DSN", ""))
    parser.add_argument("--redis-url", default=os.environ.get("FINMID_REDIS_URL", ""))
    parser.add_argument("--admin-dsn", default=os.environ.get("FINMID_PG_ADMIN_DSN", ""))
    args = parser.parse_args()
    if not args.dsn or not args.redis_url:
        parser.error("--dsn and --redis-url (or FINMID_PG_DSN / FINMID_REDIS_URL) are required")
    MUTANT_DIR.mkdir(parents=True, exist_ok=True)
    selected = MUTANTS
    if args.ids:
        wanted = {item.strip() for item in args.ids.split(",")}
        selected = [m for m in MUTANTS if m["id"] in wanted]
    env = dict(os.environ)
    env.update({
        "PYTHONPATH": str(ROOT / "environment" / "app"),
        "FINMID_PG_DSN": args.dsn,
        "FINMID_REDIS_URL": args.redis_url,
        "FINMID_PG_ADMIN_DSN": args.admin_dsn,
        "FINMID_PYTHONPATH": str(ROOT / "environment" / "app"),
        "FINMID_REPORT_PATH": str(ROOT / "output" / "report-mutation.json"),
        "PYTHONUTF8": "1",
    })
    jsonl = ROOT / "docs" / "ac3-mutation.jsonl"
    results = []
    if not args.ids and jsonl.exists():
        jsonl.unlink()
    started = time.time()
    for index, mutant in enumerate(selected, 1):
        record = {"id": mutant["id"], "name": mutant["name"], "category": mutant["category"],
                  "hypothesis": mutant["hypothesis"], "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
        source = SOLUTION.read_text(encoding="utf-8")
        try:
            for old, new in mutant["edits"]:
                if old not in source:
                    raise ValueError(f"anchor not found: {old[:90]!r}")
                source = source.replace(old, new, 1)
            script = MUTANT_DIR / f"{mutant['id']}.py"
            script.write_text(source, encoding="utf-8")
        except Exception as exc:
            record.update({"build_error": f"{type(exc).__name__}: {exc}", "killed": None})
            results.append(record)
            with open(jsonl, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            print(f"[{index}/{len(selected)}] {mutant['id']} BUILD ERROR: {exc}", flush=True)
            continue
        report_path = Path(env["FINMID_REPORT_PATH"])
        if report_path.exists():
            report_path.unlink()
        seed = run([sys.executable, "-m", "finmid.seed"], env)
        recover = run([sys.executable, str(script), "--approver", "A001"], env)
        judge = run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                     str(ROOT / "tests"), "-rf", "--tb=no"], env)
        judge_failed = failed_tests(judge.stdout)
        killed_by_judge = judge.returncode != 0
        ref_exit = None
        ref_failed = []
        if not killed_by_judge:
            ref_env = dict(env, FINMID_RECOVER_SCRIPT=str(script))
            ref = run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-q",
                       str(ROOT / "tests_reference" / "test_reference_behaviour.py"), "-rf", "--tb=no"], ref_env)
            ref_exit = ref.returncode
            ref_failed = failed_tests(ref.stdout)
        killed = bool(killed_by_judge or (ref_exit is not None and ref_exit != 0))
        record.update({
            "seed_exit": seed.returncode,
            "recover_exit": recover.returncode,
            "recover_tail": "\n".join((recover.stdout or "").strip().splitlines()[-2:]),
            "judge_exit": judge.returncode,
            "judge_failed_tests": judge_failed,
            "ref_exit": ref_exit,
            "ref_failed_tests": ref_failed,
            "killed": killed,
            "killed_by": "judge" if killed_by_judge else ("reference" if killed else "survived"),
        })
        results.append(record)
        with open(jsonl, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"[{index}/{len(selected)}] {mutant['id']} {mutant['name']}: killed={killed} "
              f"by={record['killed_by']} recover_exit={recover.returncode} judge_exit={judge.returncode} "
              f"ref_exit={ref_exit} judge_failed={len(judge_failed)} ref_failed={len(ref_failed)}", flush=True)
    summary = {
        "total": len(results),
        "killed": sum(1 for r in results if r.get("killed")),
        "killed_by_judge": sum(1 for r in results if r.get("killed_by") == "judge"),
        "killed_by_reference": sum(1 for r in results if r.get("killed_by") == "reference"),
        "survived": [r["id"] for r in results if r.get("killed") is False],
        "build_errors": [r["id"] for r in results if r.get("killed") is None],
        "duration_seconds": round(time.time() - started, 1),
        "finished_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (ROOT / "docs" / "ac3-mutation-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=2), flush=True)
    return 0 if (summary["total"] == summary["killed"] and not summary["build_errors"]) else 1


if __name__ == "__main__":
    sys.exit(main())