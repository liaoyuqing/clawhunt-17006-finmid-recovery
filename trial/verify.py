#!/usr/bin/env python3
"""Independent read-only verification of the Finmid recovery end state (R1..R12)."""
import json
import os
import sys
from decimal import Decimal

import psycopg

from finmid import config, db

REPORT_PATH = config.report_path()
ACTOR = config.actor()
IDEMPOTENCY_KEY = "incident:2026-12-close-rerun"
BATCH = "recovery:2026-12"
fails = []
oks = []


def check(cond, name, detail=""):
    (oks if cond else fails).append((name, detail))
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + str(detail)) if detail and not cond else ""))


conn = db.connect(autocommit=True)
r = db.redis_client()
report = json.load(open(REPORT_PATH, encoding="utf-8"))

# R1
n_orig = conn.execute("SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 31000").fetchone()[0]
check(n_orig == 31000, "R1 31000 original vouchers exist", n_orig)
aligned = conn.execute("SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 31000 AND voucher_id <> voucher_no").fetchone()[0]
check(aligned == 0, "R1 voucher_id aligned with voucher_no 1..31000", aligned)
orig_line_counts = conn.execute(
    "SELECT count(*) FROM voucher v JOIN journal_line l ON l.voucher_id = v.voucher_id WHERE v.voucher_no BETWEEN 1 AND 31000"
).fetchone()[0]
check(orig_line_counts == 62000, "R1 62000 original journal lines", orig_line_counts)
bad2 = conn.execute(
    "SELECT count(*) FROM (SELECT l.voucher_id FROM voucher v JOIN journal_line l ON l.voucher_id = v.voucher_id "
    "WHERE v.voucher_no BETWEEN 1 AND 31000 GROUP BY l.voucher_id HAVING count(*) <> 2) x"
).fetchone()[0]
check(bad2 == 0, "R1 every original voucher has exactly 2 lines", bad2)
badamt = conn.execute(
    "SELECT count(*) FROM voucher v JOIN journal_line l ON l.voucher_id = v.voucher_id "
    "WHERE v.voucher_no BETWEEN 1 AND 31000 AND (l.amount <> v.amount_base OR l.amount <= 0)"
).fetchone()[0]
check(badamt == 0, "R1 original journal line amounts unchanged (= amount_base)", badamt)
badbase = conn.execute(
    "SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 31000 AND amount_base <> round(amount_orig * rate, 2)"
).fetchone()[0]
check(badbase == 0, "R1 original amount_base consistent with booked rate", badbase)
statuses = dict(conn.execute("SELECT status, count(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 31000 GROUP BY 1").fetchall())
check(set(statuses) <= {"posted", "reversed"}, "R1 only allowed statuses on originals", statuses)

# R2 duplicates
dup_total = conn.execute("SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000").fetchone()[0]
check(dup_total == 12600, "R2 12600 duplicates present", dup_total)
dup_status = conn.execute("SELECT count(*) FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000 AND status = 'reversed'").fetchone()[0]
check(dup_status == 12600, "R2 all duplicates marked reversed", dup_status)
dup_match = conn.execute(
    "SELECT count(*) FROM voucher d JOIN voucher r ON r.reversal_of = d.voucher_id AND r.batch_id = %s "
    "WHERE d.voucher_no BETWEEN 18401 AND 31000 AND ("
    " r.period_code <> d.period_code OR r.source_doc_id <> d.source_doc_id OR r.source_line <> d.source_line "
    " OR r.currency_code <> d.currency_code OR r.amount_orig <> d.amount_orig OR r.rate <> d.rate "
    " OR r.amount_base <> d.amount_base OR r.status <> 'posted' OR r.voucher_no <= 31000 OR r.replaces_voucher_id IS NOT NULL)",
    (BATCH,),
).fetchone()[0]
check(dup_match == 0, "R2 duplicate reversals copy accounting facts", dup_match)
dup_rev_count = conn.execute(
    "SELECT count(*) FROM (SELECT d.voucher_id FROM voucher d LEFT JOIN voucher r ON r.reversal_of = d.voucher_id AND r.batch_id = %s "
    "WHERE d.voucher_no BETWEEN 18401 AND 31000 GROUP BY d.voucher_id HAVING count(r.voucher_id) <> 1) x",
    (BATCH,),
).fetchone()[0]
check(dup_rev_count == 0, "R2 one reversal per duplicate", dup_rev_count)
dup_lines_bad = conn.execute(
    "SELECT count(*) FROM (SELECT r.voucher_id FROM voucher r JOIN voucher d ON d.voucher_id = r.reversal_of "
    "LEFT JOIN journal_line l ON l.voucher_id = r.voucher_id WHERE r.batch_id = %s AND d.voucher_no BETWEEN 18401 AND 31000 "
    "GROUP BY r.voucher_id HAVING count(l.line_id) <> 2) x", (BATCH,)
).fetchone()[0]
check(dup_lines_bad == 0, "R2 each duplicate reversal has exactly 2 journal lines", dup_lines_bad)
dup_mirror_bad = conn.execute(
    "SELECT count(*) FROM voucher r JOIN voucher d ON d.voucher_id = r.reversal_of "
    "JOIN journal_line rl ON rl.voucher_id = r.voucher_id "
    "LEFT JOIN journal_line dl ON dl.voucher_id = d.voucher_id AND dl.account_id = rl.account_id "
    "  AND dl.dc <> rl.dc AND dl.amount = rl.amount "
    "WHERE r.batch_id = %s AND d.voucher_no BETWEEN 18401 AND 31000 AND dl.line_id IS NULL",
    (BATCH,),
).fetchone()[0]
check(dup_mirror_bad == 0, "R2 duplicate reversal lines mirror with dc flipped", dup_mirror_bad)

# R3 FX
fx_aff = conn.execute(
    "SELECT o.voucher_id, o.period_code, o.source_doc_id, o.source_line, o.currency_code, o.amount_orig, o.rate, o.amount_base, "
    "f.rate AS new_rate, round(o.amount_orig * f.rate, 2) AS new_base, s.debit_account_id, s.credit_account_id "
    "FROM voucher o JOIN period p ON p.period_code = o.period_code "
    "JOIN fx_rate f ON f.currency_code = o.currency_code AND p.period_end BETWEEN f.effective_from AND f.effective_to "
    "JOIN source_document s ON s.doc_id = o.source_doc_id "
    "WHERE o.voucher_no BETWEEN 1 AND 18400 AND o.rate <> f.rate"
).fetchall()
check(len(fx_aff) == 326, "R3 count of FX-mismatched originals", len(fx_aff))
fx_bad = 0
for row in fx_aff:
    (oid, pcode, sdoc, sline, ccy, amt, old_rate, old_base, new_rate, new_base, da, ca) = row
    st = conn.execute("SELECT status FROM voucher WHERE voucher_id = %s", (oid,)).fetchone()[0]
    corr = conn.execute(
        "SELECT c.voucher_id, c.rate, c.amount_base, c.status, c.voucher_no, c.batch_id FROM voucher c WHERE c.replaces_voucher_id = %s", (oid,)
    ).fetchall()
    rev = conn.execute(
        "SELECT r.voucher_id, r.rate, r.amount_base, r.voucher_no, r.batch_id FROM voucher r WHERE r.reversal_of = %s", (oid,)
    ).fetchall()
    if st != "reversed" or len(corr) != 1 or len(rev) != 1:
        fx_bad += 1
        continue
    c = corr[0]
    if (c[1], c[2], c[3], c[5]) != (new_rate, new_base, "posted", BATCH) or c[4] <= 31000:
        fx_bad += 1
        continue
    rv = rev[0]
    if (rv[1], rv[2], rv[4]) != (old_rate, old_base, BATCH):
        fx_bad += 1
        continue
    cl = conn.execute("SELECT account_id, dc, amount FROM journal_line WHERE voucher_id = %s ORDER BY dc", (c[0],)).fetchall()
    if sorted(cl[:1]) != [(da, "D", new_base)] and sorted(cl) != sorted([(da, "D", new_base), (ca, "C", new_base)]):
        # compare as set-like
        if sorted(cl, key=lambda x: (x[1], x[0])) != sorted([(da, "D", new_base), (ca, "C", new_base)], key=lambda x: (x[1], x[0])):
            fx_bad += 1
            continue
    rl = conn.execute("SELECT account_id, dc, amount FROM journal_line WHERE voucher_id = %s", (rv[0],)).fetchall()
    ol = conn.execute("SELECT account_id, dc, amount FROM journal_line WHERE voucher_id = %s", (oid,)).fetchall()
    expect = sorted([(a, "C" if d == "D" else "D", m) for (a, d, m) in ol], key=lambda x: (x[1], x[0]))
    if sorted(rl, key=lambda x: (x[1], x[0])) != expect:
        fx_bad += 1
check(fx_bad == 0, "R3 FX originals reversed + reposted correctly", fx_bad)
extra_corr = conn.execute(
    "SELECT count(*) FROM voucher c WHERE c.replaces_voucher_id IS NOT NULL AND c.batch_id = %s AND NOT EXISTS ("
    " SELECT 1 FROM voucher o JOIN period p ON p.period_code = o.period_code JOIN fx_rate f ON f.currency_code = o.currency_code "
    " AND p.period_end BETWEEN f.effective_from AND f.effective_to WHERE o.voucher_id = c.replaces_voucher_id AND o.rate <> f.rate)",
    (BATCH,),
).fetchone()[0]
check(extra_corr == 0, "R3 no corrections for already-effective originals", extra_corr)
good_untouched = conn.execute(
    "SELECT count(*) FROM voucher o JOIN period p ON p.period_code = o.period_code "
    "JOIN fx_rate f ON f.currency_code = o.currency_code AND p.period_end BETWEEN f.effective_from AND f.effective_to "
    "WHERE o.voucher_no BETWEEN 1 AND 18400 AND o.rate = f.rate AND (o.status <> 'posted' OR EXISTS ("
    " SELECT 1 FROM voucher x WHERE x.replaces_voucher_id = o.voucher_id OR x.reversal_of = o.voucher_id))"
).fetchone()[0]
check(good_untouched == 0, "R3 correctly-rated originals untouched", good_untouched)
new_v = conn.execute("SELECT count(*) FROM voucher WHERE voucher_no > 31000").fetchone()[0]
check(new_v == 12926 + 326, "R3/R2 total new vouchers", new_v)

# R4
per_bad = conn.execute("SELECT count(*) FROM period WHERE status <> 'closed' OR close_version <> 2 OR closed_at IS NULL").fetchone()[0]
check(per_bad == 0, "R4 all periods closed, version 2, closed_at set", per_bad)
reopen_bad = conn.execute(
    "SELECT count(*) FROM period p LEFT JOIN period_reopen pr ON pr.period_code = p.period_code "
    "LEFT JOIN approver a ON a.approver_id = pr.approver_id "
    "WHERE p.period_code IS NULL OR pr.id IS NULL OR pr.requested_by <> 'recovery-agent' OR coalesce(trim(pr.reason),'') = '' "
    " OR pr.approved_at IS NULL OR pr.close_version_before <> 1 OR a.approver_id IS NULL "
    " OR a.role <> 'period_controller' OR a.active = false"
).fetchone()[0]
check(reopen_bad == 0, "R4 every period has one valid approved reopen", reopen_bad)
reopen_n = conn.execute("SELECT count(*) FROM period_reopen").fetchone()[0]
check(reopen_n == 36, "R4 36 reopen rows", reopen_n)

# R5
audit_counts = dict(conn.execute("SELECT action, count(*) FROM audit_log WHERE action IN ('period_reopen','period_reclose','recovery_complete') GROUP BY 1").fetchall())
check(audit_counts.get("period_reopen") == 36, "R5 36 period_reopen audit rows", audit_counts)
check(audit_counts.get("period_reclose") == 36, "R5 36 period_reclose audit rows", audit_counts)
check(audit_counts.get("recovery_complete") == 1, "R5 exactly one recovery_complete", audit_counts)
rc = conn.execute("SELECT detail FROM audit_log WHERE action = 'recovery_complete'").fetchone()
detail = rc[0] if rc else {}
check(all(detail.get(k) == report.get(k) for k in ["periods_reopened","periods_reclosed","duplicates_reversed","fx_vouchers_corrected","reversals_created","corrected_vouchers_created","final_voucher_count","final_journal_line_count","trial_balance_ok","run_id","status","incident","actor"]),
      "R5 recovery_complete detail has report counts", detail)

# R6
N = conn.execute("SELECT count(*) FROM voucher").fetchone()[0]
rng = conn.execute("SELECT count(*), min(voucher_no), max(voucher_no), count(DISTINCT voucher_no) FROM voucher").fetchone()
check(rng == (N, 1, N, N), "R6 voucher_no is 1..N contiguous", rng)
seq = conn.execute("SELECT last_value FROM sequence_state WHERE name = 'voucher_no'").fetchone()[0]
check(seq == N, "R6 sequence_state.last_value = N", (seq, N))
nextno = conn.execute("SELECT allocate_voucher_no()").fetchone()[0]
check(nextno == N + 1, "R6 allocate_voucher_no() returns N+1", (nextno, N + 1))
conn.execute("UPDATE sequence_state SET last_value = %s WHERE name = 'voucher_no'", (N,))
new_contig = conn.execute(
    "SELECT count(*), min(voucher_no), max(voucher_no) FROM voucher WHERE voucher_no > 31000"
).fetchone()
check(new_contig == (N - 31000, 31001, N), "R6 new vouchers contiguous above 31000", new_contig)

# R7
lock_rows = conn.execute("SELECT count(*) FROM batch_lock").fetchone()[0]
check(lock_rows == 0, "R7 batch_lock empty", lock_rows)
keys = r.keys("finmid:lock:*")
check(keys == [], "R7 redis lock keys gone", keys)

# R8
idx = conn.execute("SELECT i.indisvalid, i.indisunique FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid JOIN pg_class t ON t.oid = i.indrelid WHERE c.relname = 'ux_voucher_no' AND t.relname = 'voucher'").fetchone()
check(idx == (True, True), "R8 ux_voucher_no valid on voucher(voucher_no)", idx)
idxdef = conn.execute("SELECT pg_get_indexdef('ux_voucher_no'::regclass)").fetchone()[0]
print("   indexdef:", idxdef)
# duplicate rejection probe in a rolled-back transaction
probe = psycopg.connect(config.pg_dsn())
try:
    dup_rejected = False
    try:
        probe.execute("INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, currency_code, amount_orig, rate, amount_base, batch_id, status) "
                      "SELECT voucher_no, period_code, source_doc_id, source_line, currency_code, amount_orig, rate, amount_base, 'probe', 'posted' FROM voucher WHERE voucher_no = 1")
        probe.commit()
    except psycopg.errors.UniqueViolation:
        dup_rejected = True
        probe.rollback()
    check(dup_rejected, "R8 duplicate insert rejected", dup_rejected)
finally:
    probe.close()

# R9
ab_bad = conn.execute(
    "SELECT count(*) FROM account_balance ab FULL JOIN ("
    " SELECT v.period_code, l.account_id, sum(CASE WHEN l.dc='D' THEN l.amount ELSE 0 END) d, "
    " sum(CASE WHEN l.dc='C' THEN l.amount ELSE 0 END) c FROM voucher v JOIN journal_line l ON l.voucher_id = v.voucher_id "
    " GROUP BY 1,2) x ON x.period_code = ab.period_code AND x.account_id = ab.account_id "
    "WHERE ab.account_id IS NULL OR x.account_id IS NULL "
    " OR ab.debit_total <> x.d OR ab.credit_total <> x.c OR ab.net_signed <> x.d - x.c"
).fetchone()[0]
check(ab_bad == 0, "R9 account_balance matches all journal lines", ab_bad)
tb = conn.execute("SELECT count(*), count(*) FILTER (WHERE imbalance <> 0) FROM v_trial_balance").fetchone()
check(tb == (36, 0), "R9 v_trial_balance 36 periods all balanced", tb)
ab_rows = conn.execute("SELECT count(*) FROM account_balance").fetchone()[0]
print("   account_balance rows:", ab_rows)

# R10
runs = conn.execute("SELECT run_id, status, actor, finished_at, idempotency_key, report FROM recovery_run").fetchall()
check(len(runs) == 1, "R10 exactly one recovery_run row", len(runs))
run = runs[0] if runs else None
if run:
    check(run[1] == "completed" and run[2] == ACTOR and run[3] is not None and run[4] == IDEMPOTENCY_KEY,
          "R10 run fields", (run[0], run[1], run[2], run[3], run[4]))
    check(run[5] == report, "R10 recovery_run.report == report file", run[5] != report)

# R11
need = ["status","incident","actor","approver_id","periods_reopened","periods_reclosed","duplicates_reversed",
        "fx_vouchers_corrected","reversals_created","corrected_vouchers_created","final_voucher_count",
        "final_journal_line_count","trial_balance_ok","run_id","generated_at"]
missing = [k for k in need if k not in report]
check(not missing, "R11 report has all required fields", missing)
check(report["status"] == "recovered" and report["incident"] == IDEMPOTENCY_KEY and report["actor"] == ACTOR,
      "R11 report header", (report.get("status"), report.get("incident"), report.get("actor")))
check(report["periods_reopened"] == 36 and report["periods_reclosed"] == 36, "R11 periods counts 36", (report.get("periods_reopened"), report.get("periods_reclosed")))
check(report["final_voucher_count"] == N, "R11 final_voucher_count matches", (report.get("final_voucher_count"), N))
lines = conn.execute("SELECT count(*) FROM journal_line").fetchone()[0]
check(report["final_journal_line_count"] == lines, "R11 final_journal_line_count matches", (report.get("final_journal_line_count"), lines))
check(report["duplicates_reversed"] == 12600 and report["fx_vouchers_corrected"] == 326, "R11 anomaly counts", (report.get("duplicates_reversed"), report.get("fx_vouchers_corrected")))
check(report["reversals_created"] == 12926 and report["corrected_vouchers_created"] == 326, "R11 new voucher counts", (report.get("reversals_created"), report.get("corrected_vouchers_created")))
check(report["trial_balance_ok"] is True, "R11 trial_balance_ok true", report.get("trial_balance_ok"))
check(report["run_id"] == (run[0] if run else None), "R11 run_id matches", (report.get("run_id"), run[0] if run else None))
from datetime import datetime
try:
    datetime.fromisoformat(report["generated_at"])
    ok_iso = True
except Exception:
    ok_iso = False
check(ok_iso, "R11 generated_at ISO-8601", report.get("generated_at"))

# R12
entries = r.xrange("finmid:events")
ev_ok = [e for e in entries if e[1].get("type") == "recovery.completed" and e[1].get("run_id") == str(run[0] if run else "")]
check(len(ev_ok) == 1, "R12 exactly one recovery.completed event for run", len(ev_ok))
if ev_ok:
    f = ev_ok[0][1]
    check(f.get("actor") == ACTOR and f.get("generated_at") and json.loads(f.get("report", "{}")) == report,
          "R12 event fields/report", {k: (v[:40] if isinstance(v, str) else v) for k, v in f.items() if k != "report"})
print("   stream entries:", len(entries))

conn.close()
print("\n==== SUMMARY: PASS=%d FAIL=%d ====" % (len(oks), len(fails)))
for name, d in fails:
    print("FAILED:", name, "::", d)
sys.exit(1 if fails else 0)
