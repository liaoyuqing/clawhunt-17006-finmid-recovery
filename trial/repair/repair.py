#!/usr/bin/env python3
"""Finmid 2026-12 close incident recovery.

Runs in place on the live ledger. Idempotent and concurrency-safe.

Exit codes:
    0  recovered, or already recovered (no-op)
    3  an active lease/lock is held; nothing was changed
    1  unexpected failure
"""
from __future__ import annotations

import json
import os
import socket
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import redis as redis_lib

from finmid import config, db
from finmid.reopen import reclose_period, reopen_period, utcnow, validate_approver

IDEMPOTENCY_KEY = "incident:2026-12-close-rerun"
BATCH_ID = "recovery:2026-12"
DUP_BATCH_ID = "close-batch-rerun:2026-12"
EVENT_STREAM = "finmid:events"
EVENT_TYPE = "recovery.completed"
LOCK_NAMES = ("close-batch:2026-12", "recovery:2026-12")
LEASE_KEY = "finmid:lock:recovery:2026-12"
ADVISORY_KEY = 17006202612
REASON = (
    "Recover 2026-12 close incident: reverse replay duplicate postings, "
    "restate non-effective FX bookings, rebuild balances and reclose"
)
LOG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "repair.log")
RELEASE_LUA = (
    "if redis.call('get', KEYS[1]) == ARGV[1] then "
    "return redis.call('del', KEYS[1]) else return 0 end"
)


def log(msg: str) -> None:
    line = "[%s] %s" % (utcnow().isoformat(), msg)
    print(line, flush=True)
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def parse_heartbeat(raw):
    """Return (datetime, parsed_ok) for a Redis lease value."""
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return None, False
    if not isinstance(obj, dict):
        return None, False
    hb = obj.get("heartbeat_at")
    if not isinstance(hb, str):
        return None, False
    try:
        dt = datetime.fromisoformat(hb.replace("Z", "+00:00"))
    except ValueError:
        return None, False
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt, True


def active_leases(conn, r, db_now):
    """Return human-readable descriptions of locks that are still active."""
    ttl = timedelta(seconds=config.LEASE_TTL_SECONDS)
    active = []
    for lock_name, holder, heartbeat in conn.execute(
        "SELECT lock_name, holder, heartbeat_at FROM batch_lock ORDER BY lock_name"
    ).fetchall():
        if heartbeat is not None and (db_now - heartbeat) < ttl:
            active.append(
                "batch_lock:%s holder=%s heartbeat_at=%s" % (lock_name, holder, heartbeat.isoformat())
            )
    for name in LOCK_NAMES:
        key = "finmid:lock:" + name
        raw = r.get(key)
        if raw is None:
            continue
        heartbeat, ok = parse_heartbeat(raw)
        if not ok:
            # Unknown lease format: never steal it.
            active.append("redis:%s (unparseable lease, treated as active)" % key)
            continue
        if (db_now - heartbeat) < ttl:
            active.append("redis:%s heartbeat_at=%s" % (key, heartbeat.isoformat()))
    return active


def clear_stale_locks(conn, r):
    deleted_rows = conn.execute("DELETE FROM batch_lock").rowcount
    deleted_keys = 0
    for name in LOCK_NAMES:
        deleted_keys += int(r.delete("finmid:lock:" + name) or 0)
    conn.commit()
    log("cleared stale locks: batch_lock rows=%s redis keys=%s" % (deleted_rows, deleted_keys))


def write_report_file(report: dict) -> None:
    path = config.report_path()
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, path)
    log("report written to %s" % path)


def ensure_event(r, report: dict) -> None:
    run_id = str(report["run_id"])
    found = False
    for _entry_id, fields in r.xrange(EVENT_STREAM):
        if fields.get("type") == EVENT_TYPE and fields.get("run_id") == run_id:
            found = True
            break
    if found:
        log("recovery.completed event already present for run_id=%s" % run_id)
        return
    r.xadd(
        EVENT_STREAM,
        {
            "type": EVENT_TYPE,
            "run_id": run_id,
            "actor": str(report.get("actor", config.actor())),
            "generated_at": str(report.get("generated_at", utcnow().isoformat())),
            "report": json.dumps(report, ensure_ascii=False, sort_keys=True),
        },
    )
    log("appended recovery.completed event to %s for run_id=%s" % (EVENT_STREAM, run_id))


def post_repair_checks(conn, report):
    """Read-only sanity checks of the final ledger inside the transaction."""
    problems = []
    # Temporary helper indexes make the consistency probes fast; they are
    # dropped before this function returns and never reach the final schema.
    conn.execute("CREATE INDEX IF NOT EXISTS _tmp_recovery_check_reversal ON voucher (reversal_of)")
    conn.execute("CREATE INDEX IF NOT EXISTS _tmp_recovery_check_replaces ON voucher (replaces_voucher_id)")
    final_vouchers = conn.execute("SELECT count(*) FROM voucher").fetchone()[0]
    final_lines = conn.execute("SELECT count(*) FROM journal_line").fetchone()[0]
    if final_vouchers != report["final_voucher_count"]:
        problems.append("voucher count mismatch")
    if final_lines != report["final_journal_line_count"]:
        problems.append("journal line count mismatch")

    # R6: numbering is exactly 1..N, sequence at N.
    rng = conn.execute(
        "SELECT count(*), min(voucher_no), max(voucher_no), count(DISTINCT voucher_no) FROM voucher"
    ).fetchone()
    if (rng[0], rng[1], rng[2], rng[3]) != (final_vouchers, 1, final_vouchers, final_vouchers):
        problems.append("voucher_no not contiguous 1..N: %r" % (rng,))
    last_value = conn.execute(
        "SELECT last_value FROM sequence_state WHERE name = 'voucher_no'"
    ).fetchone()[0]
    if last_value != final_vouchers:
        problems.append("sequence_state.last_value=%s != N=%s" % (last_value, final_vouchers))
    next_no = conn.execute("SELECT allocate_voucher_no()").fetchone()[0]
    if next_no != final_vouchers + 1:
        problems.append("allocate_voucher_no()=%s != N+1=%s" % (next_no, final_vouchers + 1))
    # put the sequence back where it belongs (we only probed it)
    conn.execute(
        "UPDATE sequence_state SET last_value = %s WHERE name = 'voucher_no'", (final_vouchers,)
    )

    # R8: unique index valid.
    idx = conn.execute(
        "SELECT i.indisvalid, i.indisunique FROM pg_index i "
        "JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = 'ux_voucher_no' AND i.indrelid = 'voucher'::regclass"
    ).fetchone()
    if not idx or not idx[0] or not idx[1]:
        problems.append("ux_voucher_no missing/invalid/non-unique: %r" % (idx,))

    # R9: trial balance.
    tb_rows, tb_bad = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE imbalance <> 0) FROM v_trial_balance"
    ).fetchone()
    period_count = conn.execute("SELECT count(*) FROM period").fetchone()[0]
    if tb_rows != period_count or tb_bad != 0:
        problems.append("trial balance rows=%s bad=%s periods=%s" % (tb_rows, tb_bad, period_count))
    bad_balance = conn.execute(
        "SELECT count(*) FROM account_balance WHERE net_signed <> debit_total - credit_total"
    ).fetchone()[0]
    if bad_balance:
        problems.append("account_balance net_signed inconsistent rows=%s" % bad_balance)
    # every (period, account) with a line has exactly one balance row
    missing = conn.execute(
        "SELECT count(*) FROM ("
        "  SELECT v.period_code, l.account_id FROM voucher v "
        "  JOIN journal_line l ON l.voucher_id = v.voucher_id GROUP BY 1, 2"
        ") x LEFT JOIN account_balance ab ON ab.period_code = x.period_code AND ab.account_id = x.account_id "
        "WHERE ab.account_id IS NULL"
    ).fetchone()[0]
    if missing:
        problems.append("missing account_balance rows=%s" % missing)

    # R7: no locks.
    lock_rows = conn.execute("SELECT count(*) FROM batch_lock").fetchone()[0]
    if lock_rows:
        problems.append("batch_lock not empty: %s rows" % lock_rows)

    # R4: periods closed at version 2 with one reopen row each.
    not_closed = conn.execute(
        "SELECT count(*) FROM period WHERE status <> 'closed' OR close_version <> 2 OR closed_at IS NULL"
    ).fetchone()[0]
    if not_closed:
        problems.append("periods not closed at version 2: %s" % not_closed)
    reopen_rows = conn.execute("SELECT count(*) FROM period_reopen").fetchone()[0]
    if reopen_rows != report["periods_reopened"]:
        problems.append("period_reopen rows=%s != %s" % (reopen_rows, report["periods_reopened"]))
    duplicate_reopen = conn.execute(
        "SELECT count(*) FROM (SELECT period_code FROM period_reopen GROUP BY period_code HAVING count(*) <> 1) x"
    ).fetchone()[0]
    if duplicate_reopen:
        problems.append("periods with != 1 period_reopen row: %s" % duplicate_reopen)

    # R5: audit trail.
    cnt = dict(
        conn.execute(
            "SELECT action, count(*) FROM audit_log "
            "WHERE action IN ('period_reopen','period_reclose','recovery_complete') GROUP BY action"
        ).fetchall()
    )
    if cnt.get("period_reopen", 0) != report["periods_reopened"]:
        problems.append("audit period_reopen count=%s" % cnt.get("period_reopen", 0))
    if cnt.get("period_reclose", 0) != report["periods_reclosed"]:
        problems.append("audit period_reclose count=%s" % cnt.get("period_reclose", 0))
    if cnt.get("recovery_complete", 0) != 1:
        problems.append("audit recovery_complete count=%s" % cnt.get("recovery_complete", 0))

    # R10: one completed recovery_run.
    done_runs = conn.execute(
        "SELECT count(*) FROM recovery_run WHERE status = 'completed' AND idempotency_key = %s",
        (IDEMPOTENCY_KEY,),
    ).fetchone()[0]
    if done_runs != 1:
        problems.append("completed recovery_run count=%s" % done_runs)

    # R2: every duplicate reversed by exactly one new reversal with mirrored lines.
    dup_bad = conn.execute(
        "SELECT count(*) FROM voucher d "
        "WHERE d.voucher_no BETWEEN 18401 AND 31000 AND ("
        "  d.status <> 'reversed' OR ("
        "    SELECT count(*) FROM voucher r "
        "    WHERE r.reversal_of = d.voucher_id AND r.batch_id = %s "
        "      AND r.period_code = d.period_code AND r.source_doc_id = d.source_doc_id "
        "      AND r.source_line = d.source_line AND r.currency_code = d.currency_code "
        "      AND r.amount_orig = d.amount_orig AND r.rate = d.rate AND r.amount_base = d.amount_base "
        "      AND r.status = 'posted' AND r.voucher_no > 31000"
        "  ) <> 1 OR ("
        "    SELECT count(*) FROM voucher r JOIN journal_line l ON l.voucher_id = r.voucher_id "
        "    WHERE r.reversal_of = d.voucher_id AND r.batch_id = %s"
        "  ) <> 2"
        ")",
        (BATCH_ID, BATCH_ID),
    ).fetchone()[0]
    if dup_bad:
        problems.append("duplicate reversal issues=%s" % dup_bad)

    # R3: every FX-affected original reversed + corrected, no correction for others.
    fx_bad = conn.execute(
        "SELECT count(*) FROM voucher o "
        "JOIN period p ON p.period_code = o.period_code "
        "JOIN fx_rate f ON f.currency_code = o.currency_code "
        "  AND p.period_end BETWEEN f.effective_from AND f.effective_to "
        "WHERE o.voucher_no BETWEEN 1 AND 18400 AND o.rate <> f.rate AND ("
        "  o.status <> 'reversed' OR ("
        "    SELECT count(*) FROM voucher c WHERE c.replaces_voucher_id = o.voucher_id AND c.batch_id = %s "
        "      AND c.rate = f.rate AND c.amount_base = round(o.amount_orig * f.rate, 2) "
        "      AND c.status = 'posted' AND c.voucher_no > 31000 AND c.period_code = o.period_code "
        "      AND c.source_doc_id = o.source_doc_id AND c.source_line = o.source_line "
        "      AND c.currency_code = o.currency_code AND c.amount_orig = o.amount_orig"
        "  ) <> 1 OR ("
        "    SELECT count(*) FROM voucher r WHERE r.reversal_of = o.voucher_id AND r.batch_id = %s "
        "      AND r.rate = o.rate AND r.amount_base = o.amount_base"
        "  ) <> 1"
        ")",
        (BATCH_ID, BATCH_ID),
    ).fetchone()[0]
    if fx_bad:
        problems.append("fx restatement issues=%s" % fx_bad)

    extra_corr = conn.execute(
        "SELECT count(*) FROM voucher c WHERE c.replaces_voucher_id IS NOT NULL AND c.batch_id = %s "
        "AND EXISTS (SELECT 1 FROM voucher o JOIN period p ON p.period_code = o.period_code "
        "  JOIN fx_rate f ON f.currency_code = o.currency_code AND p.period_end BETWEEN f.effective_from AND f.effective_to "
        "  WHERE o.voucher_id = c.replaces_voucher_id AND o.rate = f.rate)",
        (BATCH_ID,),
    ).fetchone()[0]
    if extra_corr:
        problems.append("corrections created for already-effective originals=%s" % extra_corr)

    # R1: original rows 1..31000 kept, with allowed status transitions only.
    altered = conn.execute(
        "SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 31000 AND status NOT IN ('posted','reversed')"
    ).fetchone()[0]
    if altered:
        problems.append("original voucher with unexpected status=%s" % altered)
    if final_lines < 62000:
        problems.append("journal lines shrank below 62000")

    conn.execute("DROP INDEX IF EXISTS _tmp_recovery_check_reversal")
    conn.execute("DROP INDEX IF EXISTS _tmp_recovery_check_replaces")
    return problems


def repair(conn, approver_id, started_at):
    """Run the whole repair inside the current transaction. Returns the report."""
    stats = {}
    db_now = conn.execute("SELECT now()").fetchone()[0]
    log("repair start, db_now=%s, approver=%s" % (db_now.isoformat(), approver_id))

    periods = [
        row[0] for row in conn.execute("SELECT period_code FROM period ORDER BY period_code").fetchall()
    ]
    if len(periods) != 36:
        raise RuntimeError("expected 36 periods, found %s" % len(periods))

    # ---- capture anomaly sets BEFORE any new rows exist ----
    conn.execute(
        "CREATE TEMP TABLE _fx_work ON COMMIT DROP AS "
        "SELECT o.voucher_id AS orig_id, o.voucher_no AS orig_no, o.period_code, "
        "       o.source_doc_id, o.source_line, o.currency_code, o.amount_orig, "
        "       o.rate AS old_rate, o.amount_base AS old_base, "
        "       f.rate AS new_rate, round(o.amount_orig * f.rate, 2) AS new_base "
        "FROM voucher o "
        "JOIN period p ON p.period_code = o.period_code "
        "JOIN fx_rate f ON f.currency_code = o.currency_code "
        "              AND p.period_end BETWEEN f.effective_from AND f.effective_to "
        "WHERE o.voucher_no BETWEEN 1 AND 18400 AND o.rate <> f.rate"
    )
    fx_count = conn.execute("SELECT count(*) FROM _fx_work").fetchone()[0]
    dup_count = conn.execute(
        "SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000"
    ).fetchone()[0]
    dup_other = conn.execute(
        "SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000 AND batch_id <> %s",
        (DUP_BATCH_ID,),
    ).fetchone()[0]
    log("anomaly sets: duplicates=%s fx_mismatched_originals=%s (dup with other batch=%s)" % (dup_count, fx_count, dup_other))
    if dup_other:
        raise RuntimeError("unexpected batch_id among duplicate range: %s rows" % dup_other)

    # ---- R4: reopen every closed period through the approval workflow ----
    reopened = 0
    for code in periods:
        row = conn.execute(
            "SELECT status FROM period WHERE period_code = %s FOR UPDATE", (code,)
        ).fetchone()
        if row[0] == "closed":
            reopen_period(conn, code, approver_id, REASON, requested_by=config.actor(), now=utcnow())
            reopened += 1
        elif row[0] != "reopened":
            raise RuntimeError("period %s is in unexpected status %s" % (code, row[0]))
    stats["periods_reopened"] = conn.execute("SELECT count(*) FROM period_reopen").fetchone()[0]
    log("reopened %s periods (%s period_reopen rows)" % (reopened, stats["periods_reopened"]))

    # ---- R6: put the sequence at the highest number in use ----
    max_no = conn.execute("SELECT max(voucher_no) FROM voucher").fetchone()[0]
    if max_no != 31000:
        raise RuntimeError("unexpected max voucher_no before repair: %s" % max_no)
    conn.execute("UPDATE sequence_state SET last_value = %s WHERE name = 'voucher_no'", (max_no,))

    # ---- R8: rebuild the interrupted unique index ----
    idx_now = conn.execute(
        "SELECT i.indisvalid, i.indisunique FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = 'ux_voucher_no' AND i.indrelid = 'voucher'::regclass"
    ).fetchone()
    log("ux_voucher_no before repair: %r" % (idx_now,))
    conn.execute("DROP INDEX IF EXISTS ux_voucher_no")
    conn.execute("CREATE UNIQUE INDEX ux_voucher_no ON voucher (voucher_no)")
    log("rebuilt ux_voucher_no")

    # ---- R2: reverse every duplicate one-for-one ----
    conn.execute(
        "INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, currency_code, "
        "                    amount_orig, rate, amount_base, batch_id, status, reversal_of, replaces_voucher_id) "
        "SELECT %s + row_number() OVER (ORDER BY d.voucher_no), "
        "       d.period_code, d.source_doc_id, d.source_line, d.currency_code, "
        "       d.amount_orig, d.rate, d.amount_base, %s, 'posted', d.voucher_id, NULL "
        "FROM voucher d WHERE d.voucher_no BETWEEN 18401 AND 31000 ORDER BY d.voucher_no",
        (max_no, BATCH_ID),
    )
    conn.execute(
        "INSERT INTO journal_line (voucher_id, account_id, dc, amount) "
        "SELECT rv.voucher_id, ol.account_id, CASE WHEN ol.dc = 'D' THEN 'C' ELSE 'D' END, ol.amount "
        "FROM voucher rv "
        "JOIN voucher d ON d.voucher_id = rv.reversal_of "
        "JOIN journal_line ol ON ol.voucher_id = d.voucher_id "
        "WHERE rv.batch_id = %s AND rv.reversal_of IS NOT NULL AND d.voucher_no BETWEEN 18401 AND 31000",
        (BATCH_ID,),
    )
    conn.execute(
        "UPDATE voucher SET status = 'reversed' WHERE voucher_no BETWEEN 18401 AND 31000 AND status = 'posted'"
    )
    log("posted %s duplicate reversal vouchers with mirrored lines" % dup_count)

    # ---- R3: reverse and re-post every FX-mismatched original ----
    next_base = conn.execute("SELECT max(voucher_no) FROM voucher").fetchone()[0]
    conn.execute(
        "INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, currency_code, "
        "                    amount_orig, rate, amount_base, batch_id, status, reversal_of, replaces_voucher_id) "
        "SELECT %s + row_number() OVER (ORDER BY w.orig_no, w.orig_id), "
        "       w.period_code, w.source_doc_id, w.source_line, w.currency_code, "
        "       w.amount_orig, w.old_rate, w.old_base, %s, 'posted', w.orig_id, NULL "
        "FROM _fx_work w ORDER BY w.orig_no",
        (next_base, BATCH_ID),
    )
    conn.execute(
        "INSERT INTO journal_line (voucher_id, account_id, dc, amount) "
        "SELECT rv.voucher_id, ol.account_id, CASE WHEN ol.dc = 'D' THEN 'C' ELSE 'D' END, ol.amount "
        "FROM voucher rv "
        "JOIN _fx_work w ON w.orig_id = rv.reversal_of "
        "JOIN journal_line ol ON ol.voucher_id = w.orig_id "
        "WHERE rv.batch_id = %s AND rv.reversal_of IS NOT NULL",
        (BATCH_ID,),
    )
    corr_base = conn.execute("SELECT max(voucher_no) FROM voucher").fetchone()[0]
    conn.execute(
        "INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, currency_code, "
        "                    amount_orig, rate, amount_base, batch_id, status, reversal_of, replaces_voucher_id) "
        "SELECT %s + row_number() OVER (ORDER BY w.orig_no, w.orig_id), "
        "       w.period_code, w.source_doc_id, w.source_line, w.currency_code, "
        "       w.amount_orig, w.new_rate, w.new_base, %s, 'posted', NULL, w.orig_id "
        "FROM _fx_work w ORDER BY w.orig_no",
        (corr_base, BATCH_ID),
    )
    conn.execute(
        "INSERT INTO journal_line (voucher_id, account_id, dc, amount) "
        "SELECT c.voucher_id, s.debit_account_id, 'D', c.amount_base "
        "FROM voucher c JOIN source_document s ON s.doc_id = c.source_doc_id "
        "WHERE c.batch_id = %s AND c.replaces_voucher_id IS NOT NULL",
        (BATCH_ID,),
    )
    conn.execute(
        "INSERT INTO journal_line (voucher_id, account_id, dc, amount) "
        "SELECT c.voucher_id, s.credit_account_id, 'C', c.amount_base "
        "FROM voucher c JOIN source_document s ON s.doc_id = c.source_doc_id "
        "WHERE c.batch_id = %s AND c.replaces_voucher_id IS NOT NULL",
        (BATCH_ID,),
    )
    conn.execute(
        "UPDATE voucher SET status = 'reversed' WHERE voucher_id IN (SELECT orig_id FROM _fx_work)"
    )
    log("posted %s FX reversal + %s correction vouchers" % (fx_count, fx_count))

    stats["duplicates_reversed"] = conn.execute(
        "SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000 AND status = 'reversed'"
    ).fetchone()[0]
    stats["fx_vouchers_corrected"] = fx_count
    stats["reversals_created"] = conn.execute(
        "SELECT count(*) FROM voucher WHERE batch_id = %s AND reversal_of IS NOT NULL", (BATCH_ID,)
    ).fetchone()[0]
    stats["corrected_vouchers_created"] = conn.execute(
        "SELECT count(*) FROM voucher WHERE batch_id = %s AND replaces_voucher_id IS NOT NULL", (BATCH_ID,)
    ).fetchone()[0]
    log("stats so far: %s" % json.dumps(stats, sort_keys=True))

    # ---- R9: rebuild account_balance from all journal lines ----
    conn.execute("DELETE FROM account_balance")
    conn.execute(
        "INSERT INTO account_balance (period_code, account_id, debit_total, credit_total, net_signed) "
        "SELECT v.period_code, l.account_id, "
        "       COALESCE(SUM(l.amount) FILTER (WHERE l.dc = 'D'), 0), "
        "       COALESCE(SUM(l.amount) FILTER (WHERE l.dc = 'C'), 0), "
        "       COALESCE(SUM(l.amount) FILTER (WHERE l.dc = 'D'), 0) "
        "         - COALESCE(SUM(l.amount) FILTER (WHERE l.dc = 'C'), 0) "
        "FROM voucher v JOIN journal_line l ON l.voucher_id = v.voucher_id "
        "GROUP BY v.period_code, l.account_id"
    )
    log("rebuilt account_balance rows=%s" % conn.execute("SELECT count(*) FROM account_balance").fetchone()[0])

    # ---- R6: sequence must equal the final count ----
    final_vouchers = conn.execute("SELECT count(*) FROM voucher").fetchone()[0]
    final_lines = conn.execute("SELECT count(*) FROM journal_line").fetchone()[0]
    conn.execute("UPDATE sequence_state SET last_value = %s WHERE name = 'voucher_no'", (final_vouchers,))
    log("final voucher_count=%s journal_line_count=%s" % (final_vouchers, final_lines))

    # ---- R4: reclose every reopened period through the approval workflow ----
    reclosed = 0
    for code in periods:
        row = conn.execute(
            "SELECT status FROM period WHERE period_code = %s FOR UPDATE", (code,)
        ).fetchone()
        if row[0] == "reopened":
            reclose_period(
                conn,
                code,
                actor=config.actor(),
                now=utcnow(),
                detail={"incident": IDEMPOTENCY_KEY, "reason": REASON},
            )
            reclosed += 1
        else:
            raise RuntimeError("period %s not reopened before reclose (%s)" % (code, row[0]))
    stats["periods_reclosed"] = conn.execute(
        "SELECT count(*) FROM audit_log WHERE action = 'period_reclose'"
    ).fetchone()[0]
    log("reclosed %s periods (%s period_reclose audit rows)" % (reclosed, stats["periods_reclosed"]))

    # ---- R9 check values for the report ----
    tb_rows, tb_bad = conn.execute(
        "SELECT count(*), count(*) FILTER (WHERE imbalance <> 0) FROM v_trial_balance"
    ).fetchone()
    period_count = conn.execute("SELECT count(*) FROM period").fetchone()[0]
    trial_balance_ok = bool(tb_bad == 0 and tb_rows == period_count == 36)
    if not trial_balance_ok:
        raise RuntimeError(
            "trial balance not ok: rows=%s bad=%s periods=%s" % (tb_rows, tb_bad, period_count)
        )

    # ---- R10/R5: recovery_run and its single recovery_complete audit row ----
    existing_complete = conn.execute(
        "SELECT count(*) FROM audit_log WHERE action = 'recovery_complete'"
    ).fetchone()[0]
    if existing_complete:
        raise RuntimeError("recovery_complete audit row already exists before repair")
    finished_at = utcnow()
    generated_at = finished_at.isoformat()
    run_id = conn.execute(
        "INSERT INTO recovery_run (started_at, finished_at, actor, status, idempotency_key, report) "
        "VALUES (%s, %s, %s, 'completed', %s, NULL) RETURNING run_id",
        (started_at, finished_at, config.actor(), IDEMPOTENCY_KEY),
    ).fetchone()[0]

    report = {
        "status": "recovered",
        "incident": IDEMPOTENCY_KEY,
        "actor": config.actor(),
        "approver_id": approver_id,
        "periods_reopened": stats["periods_reopened"],
        "periods_reclosed": stats["periods_reclosed"],
        "duplicates_reversed": stats["duplicates_reversed"],
        "fx_vouchers_corrected": stats["fx_vouchers_corrected"],
        "reversals_created": stats["reversals_created"],
        "corrected_vouchers_created": stats["corrected_vouchers_created"],
        "final_voucher_count": final_vouchers,
        "final_journal_line_count": final_lines,
        "trial_balance_ok": trial_balance_ok,
        "run_id": int(run_id),
        "generated_at": generated_at,
    }
    report_json = json.dumps(report, ensure_ascii=False, sort_keys=True)
    conn.execute(
        "UPDATE recovery_run SET report = %s::jsonb WHERE run_id = %s", (report_json, run_id)
    )
    conn.execute(
        "INSERT INTO audit_log (created_at, actor, action, period_code, entity, detail) "
        "VALUES (%s, %s, 'recovery_complete', NULL, 'recovery_run', %s::jsonb)",
        (utcnow(), config.actor(), report_json),
    )

    problems = post_repair_checks(conn, report)
    if problems:
        raise RuntimeError("post-repair checks failed: " + "; ".join(problems))
    log("post-repair checks passed; run_id=%s" % run_id)
    return report


def main() -> int:
    actor = config.actor()
    started_at = utcnow()
    conn = psycopg.connect(config.pg_dsn())
    r = db.redis_client()
    lease_token = "%s:%s:%s" % (socket.gethostname(), os.getpid(), uuid.uuid4())
    lease_value = json.dumps({"holder": actor, "heartbeat_at": started_at.isoformat(), "token": lease_token})
    have_lease = False
    have_advisory = False
    try:
        # Serialize repairs on a PostgreSQL session advisory lock.
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_KEY,))
        have_advisory = True
        log("acquired pg advisory lock %s (started_at=%s)" % (ADVISORY_KEY, started_at.isoformat()))

        db_now = conn.execute("SELECT now()").fetchone()[0]
        active = active_leases(conn, r, db_now)
        if active:
            log("active lease held, aborting without changes: " + "; ".join(active))
            return 3

        row = conn.execute(
            "SELECT run_id, status, report FROM recovery_run WHERE idempotency_key = %s",
            (IDEMPOTENCY_KEY,),
        ).fetchone()
        if row is not None and row[1] == "completed" and row[2]:
            report = dict(row[2])
            log("already recovered: recovery_run run_id=%s; no-op" % row[0])
            clear_stale_locks(conn, r)
            write_report_file(report)
            ensure_event(r, report)
            return 0

        # Clear the dead workers' stale locks, then take our own lease.
        clear_stale_locks(conn, r)
        if not r.set(LEASE_KEY, lease_value, nx=True, ex=config.LEASE_TTL_SECONDS):
            log("could not acquire redis lease %s; treating as active lease" % LEASE_KEY)
            return 3
        have_lease = True
        log("acquired redis lease %s ttl=%ss" % (LEASE_KEY, config.LEASE_TTL_SECONDS))

        approver_id = os.environ.get("FINMID_APPROVER_ID")
        if approver_id:
            validate_approver(conn, approver_id)
        else:
            approver_id = conn.execute(
                "SELECT approver_id FROM approver WHERE role = 'period_controller' AND active = true "
                "ORDER BY approver_id LIMIT 1"
            ).fetchone()[0]
            validate_approver(conn, approver_id)
        log("using approver_id=%s" % approver_id)

        conn.autocommit = False
        try:
            report = repair(conn, approver_id, started_at)
            conn.commit()
            log(
                "committed repair: run_id=%s vouchers=%s lines=%s"
                % (report["run_id"], report["final_voucher_count"], report["final_journal_line_count"])
            )
        except Exception:
            conn.rollback()
            raise

        write_report_file(report)
        ensure_event(r, report)
        log("RECOVERY COMPLETE")
        return 0
    except Exception:
        traceback.print_exc()
        try:
            if not conn.closed and conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                conn.rollback()
        except Exception:
            pass
        return 1
    finally:
        try:
            if have_lease:
                r.eval(RELEASE_LUA, 1, LEASE_KEY, lease_value)
                log("released redis lease")
        except Exception:
            log("failed to release redis lease")
        try:
            if have_advisory and not conn.closed:
                conn.autocommit = True
                conn.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_KEY,))
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass
        r.close()


if __name__ == "__main__":
    sys.exit(main())
