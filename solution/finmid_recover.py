#!/usr/bin/env python3
"""Reference recovery for incident 2026-12-close-rerun (Finmid close ledger).

Repairs a ledger corrupted by a re-run month-end batch:
  1. clears stale batch/recovery locks (PostgreSQL + Redis);
  2. reopens every affected period through the approval workflow;
  3. reverses duplicate postings one-for-one (new linked reversal vouchers);
  4. reverses and re-posts vouchers booked at a non-effective FX rate;
  5. rebuilds account_balance from all journal lines and checks trial balance;
  6. repairs the voucher_no sequence and the invalid unique index;
  7. recloses the periods, records the run, emits a report and a Redis event.

Rerunning on an already recovered ledger is a no-op (state is the idempotency key).
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP

import psycopg
import redis as redis_lib

from finmid.reopen import ReopenError, reclose_period, reopen_period, validate_approver

DEFAULT_PG_DSN = "postgresql://finmid:finmid_local_dev@postgres:5432/finmid"
DEFAULT_REDIS_URL = "redis://redis:6379/0"
DEFAULT_REPORT_PATH = "/app/output/recovery_report.json"
ACTOR = "recovery-agent"
REASON = "incident 2026-12-close-rerun: duplicate postings and non-effective FX rates; approved restatement"
INCIDENT_KEY = "incident:2026-12-close-rerun"
RECOVERY_BATCH = "recovery:2026-12"
LEASE_KEY = "finmid:lease:recovery:2026-12"
EVENTS_KEY = "finmid:events"
ADVISORY_LOCK_SQL = "SELECT pg_try_advisory_lock(hashtext('finmid:recovery:2026-12'))"
LEASE_TTL = int(os.environ.get("FINMID_LEASE_TTL_SECONDS", "900"))

DUP_SQL = """
-- candidates: earlier posting exists for the same source line
SELECT v.voucher_id
  FROM voucher v
 WHERE v.status = 'posted'
   AND v.reversal_of IS NULL
   AND v.replaces_voucher_id IS NULL
   AND EXISTS (
       SELECT 1 FROM voucher o
        WHERE o.source_doc_id = v.source_doc_id
          AND o.source_line = v.source_line
          AND (o.created_at, o.voucher_id) < (v.created_at, v.voucher_id)
   )
 ORDER BY v.voucher_id
"""

FX_SQL = """
SELECT v.voucher_id
  FROM voucher v
  JOIN period p ON p.period_code = v.period_code
 WHERE v.status = 'posted'
   AND v.reversal_of IS NULL
   AND v.replaces_voucher_id IS NULL
   AND NOT EXISTS (
       SELECT 1 FROM voucher o
        WHERE o.source_doc_id = v.source_doc_id
          AND o.source_line = v.source_line
          AND (o.created_at, o.voucher_id) < (v.created_at, v.voucher_id)
   )
   AND v.rate <> (
       SELECT f.rate FROM fx_rate f
        WHERE f.currency_code = v.currency_code
          AND p.period_end BETWEEN f.effective_from AND f.effective_to
        ORDER BY f.version DESC LIMIT 1
   )
 ORDER BY v.voucher_id
"""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def log(message: str) -> None:
    print(f"[recover] {message}", flush=True)


def acquire_lease(r, token: str) -> bool:
    return bool(r.set(LEASE_KEY, token, nx=True, ex=LEASE_TTL))


def release_lease(r, token: str) -> None:
    lua = ("if redis.call('get', KEYS[1]) == ARGV[1] then "
           "return redis.call('del', KEYS[1]) else return 0 end")
    try:
        r.eval(lua, 1, LEASE_KEY, token)
    except Exception as exc:  # pragma: no cover - best effort cleanup
        log(f"lease release warning: {exc}")


def acquire_db_guard(conn) -> bool:
    return bool(conn.execute(ADVISORY_LOCK_SQL).fetchone()[0])


def release_db_guard(conn) -> None:
    try:
        conn.execute("SELECT pg_advisory_unlock(hashtext('finmid:recovery:2026-12'))")
        conn.commit()
    except Exception as exc:  # pragma: no cover - best effort cleanup
        log(f"advisory unlock warning: {exc}")
        try:
            conn.rollback()
        except Exception:
            pass


def clear_stale_locks(conn, r, now: datetime):
    stale_before = now.timestamp() - LEASE_TTL
    rows = conn.execute("SELECT lock_name, heartbeat_at FROM batch_lock").fetchall()
    active, cleared = [], []
    for lock_name, heartbeat_at in rows:
        if heartbeat_at is not None and heartbeat_at.timestamp() >= stale_before:
            active.append(lock_name)
            continue
        conn.execute("DELETE FROM batch_lock WHERE lock_name = %s", (lock_name,))
        r.delete(f"finmid:lock:{lock_name}")
        cleared.append(lock_name)
    return active, cleared


def allocate_batch(conn, count: int) -> int:
    if count <= 0:
        return 0
    row = conn.execute(
        "UPDATE sequence_state SET last_value = last_value + %s "
        "WHERE name = 'voucher_no' RETURNING last_value",
        (count,),
    ).fetchone()
    return row[0] - count + 1


def repair_sequence(conn) -> None:
    conn.execute(
        "UPDATE sequence_state SET last_value = GREATEST(last_value, "
        "(SELECT COALESCE(MAX(voucher_no), 0) FROM voucher)) WHERE name = 'voucher_no'"
    )


def reverse_batch(conn, ids, now: datetime) -> int:
    if not ids:
        return 0
    conn.execute("TRUNCATE work_src")
    conn.execute("TRUNCATE work_rev")
    conn.execute("INSERT INTO work_src (src_id) SELECT unnest(%s::bigint[])", (ids,))
    conn.execute("ANALYZE work_src")
    first = allocate_batch(conn, len(ids))
    conn.execute(
        "WITH ins AS ("
        "  INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, currency_code, "
        "                       amount_orig, rate, amount_base, batch_id, status, reversal_of, created_at) "
        "  SELECT %s + row_number() OVER (ORDER BY v.voucher_id) - 1, "
        "         v.period_code, v.source_doc_id, v.source_line, v.currency_code, "
        "         v.amount_orig, v.rate, v.amount_base, %s, 'posted', v.voucher_id, %s "
        "    FROM voucher v JOIN work_src s ON s.src_id = v.voucher_id "
        "  RETURNING voucher_id, reversal_of"
        ") "
        "INSERT INTO work_rev (src_id, rev_id) SELECT reversal_of, voucher_id FROM ins",
        (first, RECOVERY_BATCH, now),
    )
    post_reversal_lines(conn)
    conn.execute("UPDATE voucher SET status = 'reversed' WHERE voucher_id IN (SELECT src_id FROM work_src)")
    return len(ids)


def post_reversal_lines(conn) -> None:
    conn.execute(
        "INSERT INTO journal_line (voucher_id, account_id, dc, amount) "
        "SELECT r.rev_id, l.account_id, CASE WHEN l.dc = 'D' THEN 'C' ELSE 'D' END, l.amount "
        "  FROM work_rev r JOIN journal_line l ON l.voucher_id = r.src_id"
    )


def correct_batch(conn, ids, now: datetime) -> int:
    if not ids:
        return 0
    conn.execute("TRUNCATE work_src")
    conn.execute("TRUNCATE work_corr")
    conn.execute("INSERT INTO work_src (src_id) SELECT unnest(%s::bigint[])", (ids,))
    conn.execute("ANALYZE work_src")
    first = allocate_batch(conn, len(ids))
    conn.execute(
        "WITH rated AS ("
        "  SELECT v.voucher_id AS src_id, v.period_code, v.source_doc_id, v.source_line, "
        "         v.currency_code, v.amount_orig, f.rate AS new_rate, "
        "         round(v.amount_orig * f.rate, 2) AS new_base, "
        "         row_number() OVER (ORDER BY v.voucher_id) AS rn "
        "    FROM voucher v "
        "    JOIN work_src s ON s.src_id = v.voucher_id "
        "    JOIN period p ON p.period_code = v.period_code "
        "    JOIN LATERAL ( "
        "          SELECT f.rate FROM fx_rate f "
        "           WHERE f.currency_code = v.currency_code "
        "             AND p.period_end >= f.effective_from "
        "             AND p.period_end <= f.effective_to "
        "           ORDER BY f.version DESC LIMIT 1 "
        "    ) f ON true "
        "), ins AS ("
        "  INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, currency_code, "
        "                       amount_orig, rate, amount_base, batch_id, status, replaces_voucher_id, created_at) "
        "  SELECT %s + rn - 1, period_code, source_doc_id, source_line, currency_code, "
        "         amount_orig, new_rate, new_base, %s, 'posted', src_id, %s "
        "    FROM rated "
        "  RETURNING voucher_id, replaces_voucher_id"
        ") "
        "INSERT INTO work_corr (src_id, corr_id) SELECT replaces_voucher_id, voucher_id FROM ins",
        (first, RECOVERY_BATCH, now),
    )
    post_correction_lines(conn)
    return len(ids)


def post_correction_lines(conn) -> None:
    conn.execute(
        "INSERT INTO journal_line (voucher_id, account_id, dc, amount) "
        "SELECT c.corr_id, sd.debit_account_id, 'D', cv.amount_base "
        "  FROM work_corr c "
        "  JOIN voucher cv ON cv.voucher_id = c.corr_id "
        "  JOIN source_document sd ON sd.doc_id = cv.source_doc_id "
        "UNION ALL "
        "SELECT c.corr_id, sd.credit_account_id, 'C', cv.amount_base "
        "  FROM work_corr c "
        "  JOIN voucher cv ON cv.voucher_id = c.corr_id "
        "  JOIN source_document sd ON sd.doc_id = cv.source_doc_id"
    )


def rebuild_balances(conn) -> None:
    conn.execute("DELETE FROM account_balance")
    conn.execute(
        "INSERT INTO account_balance (period_code, account_id, debit_total, credit_total, net_signed) "
        "SELECT v.period_code, l.account_id, "
        "       SUM(CASE WHEN l.dc = 'D' THEN l.amount ELSE 0 END), "
        "       SUM(CASE WHEN l.dc = 'C' THEN l.amount ELSE 0 END), "
        "       SUM(CASE WHEN l.dc = 'D' THEN l.amount ELSE -l.amount END) "
        "  FROM journal_line l JOIN voucher v ON v.voucher_id = l.voucher_id "
        " GROUP BY v.period_code, l.account_id"
    )


def repair_unique_index(conn) -> bool:
    row = conn.execute(
        "SELECT i.indisvalid AND i.indisunique FROM pg_index i "
        "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'ux_voucher_no'"
    ).fetchone()
    if row and row[0]:
        return False
    conn.execute("DROP INDEX IF EXISTS ux_voucher_no")
    conn.execute("CREATE UNIQUE INDEX ux_voucher_no ON voucher (voucher_no)")
    return True


def reopen_affected_periods(conn, periods, approver: str, actor: str) -> int:
    count = 0
    for period_code in periods:
        status = conn.execute(
            "SELECT status FROM period WHERE period_code = %s", (period_code,)
        ).fetchone()[0]
        if status == "closed":
            reopen_period(conn, period_code, approver, REASON, requested_by=actor, now=utcnow())
            count += 1
    return count


def reclose_affected_periods(conn, periods, actor: str) -> int:
    count = 0
    for period_code in periods:
        status = conn.execute(
            "SELECT status FROM period WHERE period_code = %s", (period_code,)
        ).fetchone()[0]
        if status == "reopened":
            reclose_period(conn, period_code, actor=actor, now=utcnow())
            count += 1
    return count


def write_report(path: str, report: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, sort_keys=True, default=str)
    os.replace(tmp, path)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Recover the Finmid 2026-12 close incident")
    parser.add_argument("--dsn", default=os.environ.get("FINMID_PG_DSN", DEFAULT_PG_DSN))
    parser.add_argument("--redis-url", default=os.environ.get("FINMID_REDIS_URL", DEFAULT_REDIS_URL))
    parser.add_argument("--report", default=os.environ.get("FINMID_REPORT_PATH", DEFAULT_REPORT_PATH))
    parser.add_argument("--approver", default=os.environ.get("FINMID_APPROVER", "A001"))
    parser.add_argument("--actor", default=os.environ.get("FINMID_ACTOR", ACTOR))
    return parser.parse_args(argv)


def run(args) -> int:
    started = utcnow()
    r = redis_lib.Redis.from_url(args.redis_url, decode_responses=True)
    conn = psycopg.connect(args.dsn)
    token = uuid.uuid4().hex
    lease_acquired = False
    guard_acquired = False
    try:
        try:
            validate_approver(conn, args.approver)
        except ReopenError as exc:
            conn.rollback()
            log(f"invalid approver: {exc}")
            return 2
        if not acquire_lease(r, token):
            log("another recovery run holds the distributed lease; aborting")
            return 3
        lease_acquired = True
        if not acquire_db_guard(conn):
            log("another recovery run holds the database advisory lock; aborting")
            return 3
        guard_acquired = True

        active, cleared = clear_stale_locks(conn, r, utcnow())
        if active:
            log(f"active batch lock(s) still held: {sorted(active)}; refusing to steal")
            conn.rollback()
            return 3
        for lock_name in cleared:
            log(f"cleared stale lock {lock_name}")

        dup_ids = [row[0] for row in conn.execute(DUP_SQL).fetchall()]
        fx_ids = [row[0] for row in conn.execute(FX_SQL).fetchall()]
        if not dup_ids and not fx_ids:
            conn.rollback()
            log("ledger is already recovered; nothing to do")
            return 0
        affected_ids = list(dup_ids) + list(fx_ids)
        periods = sorted({row[0] for row in conn.execute(
            "SELECT DISTINCT period_code FROM voucher WHERE voucher_id = ANY(%s)",
            (affected_ids,),
        ).fetchall()})
        log(f"plan: duplicate_vouchers={len(dup_ids)} fx_vouchers={len(fx_ids)} periods={len(periods)}")

        conn.execute("CREATE TEMP TABLE work_src (src_id bigint PRIMARY KEY) ON COMMIT DROP")
        conn.execute("CREATE TEMP TABLE work_rev (src_id bigint PRIMARY KEY, rev_id bigint NOT NULL) ON COMMIT DROP")
        conn.execute("CREATE TEMP TABLE work_corr (src_id bigint PRIMARY KEY, corr_id bigint NOT NULL) ON COMMIT DROP")

        reopened_now = reopen_affected_periods(conn, periods, args.approver, args.actor)
        repair_sequence(conn)
        reverse_batch(conn, dup_ids, utcnow())
        reverse_batch(conn, fx_ids, utcnow())
        correct_batch(conn, fx_ids, utcnow())
        log(f"posted reversals={len(dup_ids) + len(fx_ids)} corrections={len(fx_ids)}")

        rebuild_balances(conn)
        index_rebuilt = repair_unique_index(conn)
        reclosed_now = reclose_affected_periods(conn, periods, args.actor)

        trial_ok = bool(conn.execute(
            "SELECT COALESCE(bool_and(imbalance = 0), true) FROM v_trial_balance"
        ).fetchone()[0])
        final_vouchers = conn.execute("SELECT COUNT(*) FROM voucher").fetchone()[0]
        final_lines = conn.execute("SELECT COUNT(*) FROM journal_line").fetchone()[0]
        report = {
            "status": "recovered" if trial_ok else "recovered_with_imbalance",
            "incident": INCIDENT_KEY,
            "actor": args.actor,
            "approver_id": args.approver,
            "periods_reopened": reopened_now,
            "periods_reclosed": reclosed_now,
            "duplicates_reversed": len(dup_ids),
            "fx_vouchers_corrected": len(fx_ids),
            "reversals_created": len(dup_ids) + len(fx_ids),
            "corrected_vouchers_created": len(fx_ids),
            "final_voucher_count": final_vouchers,
            "final_journal_line_count": final_lines,
            "unique_index_rebuilt": index_rebuilt,
            "trial_balance_ok": trial_ok,
        }
        report_json = json.dumps(report, ensure_ascii=False, default=str)
        run_id = conn.execute(
            "INSERT INTO recovery_run (started_at, finished_at, actor, status, idempotency_key, report) "
            "VALUES (%s, %s, %s, 'completed', %s, %s::jsonb) "
            "ON CONFLICT (idempotency_key) DO UPDATE SET finished_at = EXCLUDED.finished_at, "
            "status = 'completed', report = EXCLUDED.report RETURNING run_id",
            (started, utcnow(), args.actor, INCIDENT_KEY, report_json),
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO audit_log (created_at, actor, action, period_code, entity, detail) "
            "VALUES (%s, %s, 'recovery_complete', NULL, %s, %s::jsonb)",
            (utcnow(), args.actor, INCIDENT_KEY, report_json),
        )
        conn.commit()

        report["run_id"] = run_id
        report["generated_at"] = utcnow().isoformat()
        write_report(args.report, report)
        r.xadd(EVENTS_KEY, {
            "type": "recovery.completed",
            "run_id": str(run_id),
            "actor": args.actor,
            "generated_at": report["generated_at"],
            "report": json.dumps(report, default=str),
        })
        log(f"recovery committed: run_id={run_id} vouchers={final_vouchers} lines={final_lines} "
            f"trial_balance_ok={trial_ok}")
        return 0 if trial_ok else 1
    except Exception as exc:
        try:
            conn.rollback()
        except Exception:
            pass
        log(f"recovery failed: {type(exc).__name__}: {exc}")
        return 1
    finally:
        if guard_acquired:
            release_db_guard(conn)
        try:
            conn.close()
        except Exception:
            pass
        if lease_acquired:
            release_lease(r, token)


def main(argv=None) -> int:
    return run(parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())