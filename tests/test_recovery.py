"""Judge suite for the Finmid 2026-12 close incident recovery task.

Every assertion is derived from the synthetic source documents, the fx_rate
table and tests/golden.json (computed from the seed at build time). The suite
never imports the reference solution.
"""
import json
import os
from decimal import Decimal

import psycopg
import pytest

from conftest import q2


def test_seed_ledger_is_preserved(conn, golden):
    counts = conn.execute(
        "SELECT (SELECT COUNT(*) FROM period), (SELECT COUNT(*) FROM currency), "
        "       (SELECT COUNT(*) FROM account), (SELECT COUNT(*) FROM source_document)"
    ).fetchone()
    assert counts == (36, 12, 8000, 18400)
    row = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT voucher_no), MIN(voucher_no), MAX(voucher_no), "
        "       COUNT(DISTINCT voucher_id) "
        "  FROM voucher WHERE voucher_no BETWEEN 1 AND 31000"
    ).fetchone()
    assert row == (31000, 31000, 1, 31000, 31000), f"seed vouchers altered: {row}"
    lines = conn.execute(
        "SELECT COUNT(*) FROM journal_line l JOIN voucher v ON v.voucher_id = l.voucher_id "
        " WHERE v.voucher_no BETWEEN 1 AND 31000"
    ).fetchone()[0]
    assert lines == 62000, f"seed journal lines altered: {lines}"
    changed = conn.execute(
        "SELECT COUNT(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 31000 "
        "   AND (amount_base <> round(amount_orig * rate, 2) "
        "        OR amount_orig <= 0 OR rate <= 0 OR source_line <> 1)"
    ).fetchone()[0]
    assert changed == 0, f"{changed} seed vouchers had accounting fields altered"


def test_periods_reclosed_with_approved_reopen(conn):
    periods = conn.execute(
        "SELECT period_code, status, close_version, closed_at FROM period ORDER BY period_code"
    ).fetchall()
    assert len(periods) == 36
    for period_code, status, close_version, closed_at in periods:
        assert status == "closed", f"{period_code} status={status}"
        assert close_version == 2, f"{period_code} close_version={close_version}"
        assert closed_at is not None, f"{period_code} closed_at missing"
    reopens = conn.execute(
        "SELECT r.period_code, r.requested_by, r.reason, r.approver_id, r.approved_at, "
        "       r.close_version_before, a.role, a.active "
        "  FROM period_reopen r JOIN approver a ON a.approver_id = r.approver_id "
        " ORDER BY r.period_code"
    ).fetchall()
    assert len(reopens) == 36, f"expected one reopen record per period, got {len(reopens)}"
    assert len({row[0] for row in reopens}) == 36
    for period_code, requested_by, reason, approver_id, approved_at, before, role, active in reopens:
        assert requested_by == "recovery-agent", f"{period_code} requested_by={requested_by}"
        assert reason and reason.strip(), f"{period_code} reopen reason is empty"
        assert approved_at is not None
        assert role == "period_controller" and active, f"{period_code} approver {approver_id} invalid ({role}, {active})"
        assert before == 1, f"{period_code} close_version_before={before}"


def test_audit_trail_records_reopen_reclose_and_recovery(conn, golden):
    rows = conn.execute(
        "SELECT action, COUNT(*), COUNT(DISTINCT period_code) FROM audit_log "
        " WHERE action IN ('period_reopen', 'period_reclose', 'recovery_complete') "
        " GROUP BY action"
    ).fetchall()
    counts = {row[0]: (row[1], row[2]) for row in rows}
    assert counts.get("period_reopen") == (36, 36), counts
    assert counts.get("period_reclose") == (36, 36), counts
    assert counts.get("recovery_complete", (0, 0))[0] == 1, counts
    detail = conn.execute(
        "SELECT detail FROM audit_log WHERE action = 'recovery_complete' ORDER BY id DESC LIMIT 1"
    ).fetchone()[0]
    assert detail["duplicates_reversed"] == golden["duplicate_vouchers"]
    assert detail["fx_vouchers_corrected"] == golden["fx_affected_originals"]
    assert detail["final_voucher_count"] == golden["expected_final_vouchers"]


def test_duplicate_vouchers_reversed_one_for_one(conn, golden):
    dup_ids = [row[0] for row in conn.execute(
        "SELECT voucher_id FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000 ORDER BY voucher_no"
    ).fetchall()]
    assert len(dup_ids) == golden["duplicate_vouchers"] == 12600
    reversed_count = conn.execute(
        "SELECT COUNT(*) FROM voucher WHERE voucher_no BETWEEN 18401 AND 31000 AND status = 'reversed'"
    ).fetchone()[0]
    assert reversed_count == len(dup_ids), f"only {reversed_count} duplicates marked reversed"
    rev_counts = dict(conn.execute(
        "SELECT reversal_of, COUNT(*) FROM voucher WHERE reversal_of IS NOT NULL GROUP BY reversal_of"
    ).fetchall())
    missing = [vid for vid in dup_ids if rev_counts.get(vid) != 1]
    assert not missing, f"{len(missing)} duplicates without exactly one linked reversal (first: {missing[:3]})"
    bad = conn.execute(
        "SELECT COUNT(*) FROM voucher r JOIN voucher d ON d.voucher_id = r.reversal_of "
        " WHERE d.voucher_no BETWEEN 18401 AND 31000 "
        "   AND (r.status <> 'posted' OR r.voucher_no <= 31000 "
        "        OR r.period_code <> d.period_code OR r.source_doc_id <> d.source_doc_id "
        "        OR r.source_line <> d.source_line OR r.currency_code <> d.currency_code "
        "        OR r.amount_orig <> d.amount_orig OR r.amount_base <> d.amount_base "
        "        OR r.rate <> d.rate OR r.replaces_voucher_id IS NOT NULL)"
    ).fetchone()[0]
    assert bad == 0, f"{bad} reversal vouchers do not match their duplicate"
    broken_lines = conn.execute(
        "SELECT COUNT(*) FROM ("
        "  SELECT d.voucher_id FROM voucher r JOIN voucher d ON d.voucher_id = r.reversal_of "
        "   WHERE d.voucher_no BETWEEN 18401 AND 31000 "
        "     AND (SELECT COUNT(*) FROM journal_line l WHERE l.voucher_id = r.voucher_id) <> 2"
        "  UNION ALL "
        "  SELECT d.voucher_id FROM voucher r JOIN voucher d ON d.voucher_id = r.reversal_of "
        "    JOIN journal_line dl ON dl.voucher_id = d.voucher_id "
        "   WHERE d.voucher_no BETWEEN 18401 AND 31000 "
        "     AND NOT EXISTS (SELECT 1 FROM journal_line rl WHERE rl.voucher_id = r.voucher_id "
        "                     AND rl.account_id = dl.account_id "
        "                     AND rl.dc = CASE dl.dc WHEN 'D' THEN 'C' ELSE 'D' END "
        "                     AND rl.amount = dl.amount)"
        ") x"
    ).fetchone()[0]
    assert broken_lines == 0, f"{broken_lines} reversal vouchers do not mirror the original lines"
    kept = conn.execute(
        "SELECT COUNT(*) FROM voucher d WHERE d.voucher_no BETWEEN 18401 AND 31000 "
        "   AND (SELECT COUNT(*) FROM journal_line l WHERE l.voucher_id = d.voucher_id) <> 2"
    ).fetchone()[0]
    assert kept == 0, f"{kept} duplicate vouchers lost their original journal lines"


def test_fx_originals_reversed_and_reposted_at_effective_rate(conn, golden, effective):
    originals = conn.execute(
        "SELECT voucher_id, period_code, currency_code, amount_orig, rate, amount_base, status "
        "  FROM voucher WHERE voucher_no BETWEEN 1 AND 18400 ORDER BY voucher_no"
    ).fetchall()
    affected = [row for row in originals if Decimal(row[4]) != effective[(row[1], row[2])]]
    assert len(affected) == golden["fx_affected_originals"], \
        f"expected {golden['fx_affected_originals']} mis-rated originals, found {len(affected)}"
    assert len(affected) > 0
    corrections = conn.execute(
        "SELECT COUNT(*) FROM voucher WHERE replaces_voucher_id IS NOT NULL"
    ).fetchone()[0]
    assert corrections == len(affected), f"corrections={corrections}, affected={len(affected)}"
    reversed_originals = conn.execute(
        "SELECT COUNT(*) FROM voucher WHERE voucher_no BETWEEN 1 AND 18400 AND status = 'reversed'"
    ).fetchone()[0]
    assert reversed_originals == len(affected)
    for voucher_id, period_code, currency_code, amount_orig, rate, amount_base, status in affected:
        assert status == "reversed", f"original {voucher_id} not marked reversed"
        rev = conn.execute(
            "SELECT voucher_id, voucher_no, amount_base, rate, status FROM voucher WHERE reversal_of = %s",
            (voucher_id,),
        ).fetchall()
        assert len(rev) == 1, f"original {voucher_id} needs exactly one reversal"
        assert rev[0][1] > 31000 and rev[0][2] == amount_base and rev[0][3] == rate and rev[0][4] == "posted"
        corr = conn.execute(
            "SELECT voucher_id, voucher_no, rate, amount_base, amount_orig, status, period_code, "
            "       currency_code, source_doc_id FROM voucher WHERE replaces_voucher_id = %s",
            (voucher_id,),
        ).fetchall()
        assert len(corr) == 1, f"original {voucher_id} needs exactly one correction"
        corr_id, corr_no, corr_rate, corr_base, corr_orig, corr_status, corr_period, corr_cur, corr_doc = corr[0]
        expected_rate = effective[(period_code, currency_code)]
        expected_base = q2(Decimal(amount_orig) * expected_rate)
        assert Decimal(corr_rate) == expected_rate, f"{voucher_id}: correction rate {corr_rate} != {expected_rate}"
        assert Decimal(corr_base) == expected_base, f"{voucher_id}: correction base {corr_base} != {expected_base}"
        assert Decimal(corr_orig) == Decimal(amount_orig) and corr_status == "posted"
        assert corr_no > 31000 and corr_period == period_code and corr_cur == currency_code
        source = conn.execute(
            "SELECT debit_account_id, credit_account_id FROM source_document WHERE doc_id = %s",
            (corr_doc,),
        ).fetchone()
        lines = {(account_id, dc): amount for account_id, dc, amount in conn.execute(
            "SELECT account_id, dc, amount FROM journal_line WHERE voucher_id = %s", (corr_id,)
        ).fetchall()}
        assert lines == {(source[0], "D"): expected_base, (source[1], "C"): expected_base}, \
            f"{voucher_id}: correction lines {lines}"


def test_net_balances_match_effective_rate_oracle(conn, expected_nets):
    rows = conn.execute(
        "SELECT v.period_code, l.account_id, "
        "       SUM(CASE WHEN l.dc = 'D' THEN l.amount ELSE -l.amount END) "
        "  FROM journal_line l JOIN voucher v ON v.voucher_id = l.voucher_id "
        " GROUP BY 1, 2"
    ).fetchall()
    actual = {(period_code, account_id): Decimal(net) for period_code, account_id, net in rows}
    keys = set(actual) | set(expected_nets)
    mismatches = [(key, actual.get(key, Decimal("0")), expected_nets.get(key, Decimal("0")))
                  for key in keys
                  if actual.get(key, Decimal("0")) != expected_nets.get(key, Decimal("0"))]
    assert not mismatches, f"{len(mismatches)} account balances off oracle (first: {mismatches[:3]})"
    unbalanced = conn.execute(
        "SELECT COUNT(*) FROM (SELECT voucher_id FROM journal_line GROUP BY voucher_id "
        "   HAVING SUM(CASE WHEN dc = 'D' THEN amount ELSE -amount END) <> 0) x"
    ).fetchone()[0]
    assert unbalanced == 0, f"{unbalanced} unbalanced vouchers"
    wrong_lines = conn.execute(
        "SELECT COUNT(*) FROM voucher v WHERE (SELECT COUNT(*) FROM journal_line l "
        "   WHERE l.voucher_id = v.voucher_id) <> 2"
    ).fetchone()[0]
    assert wrong_lines == 0, f"{wrong_lines} vouchers without exactly two journal lines"


def test_account_balance_table_and_trial_balance(conn, golden):
    lines = conn.execute(
        "SELECT v.period_code, l.account_id, "
        "       SUM(CASE WHEN l.dc = 'D' THEN l.amount ELSE 0 END), "
        "       SUM(CASE WHEN l.dc = 'C' THEN l.amount ELSE 0 END) "
        "  FROM journal_line l JOIN voucher v ON v.voucher_id = l.voucher_id GROUP BY 1, 2"
    ).fetchall()
    expected = {(pc, aid): (Decimal(d), Decimal(c), Decimal(d) - Decimal(c)) for pc, aid, d, c in lines}
    rows = conn.execute(
        "SELECT period_code, account_id, debit_total, credit_total, net_signed FROM account_balance"
    ).fetchall()
    actual = {(pc, aid): (Decimal(d), Decimal(c), Decimal(n)) for pc, aid, d, c, n in rows}
    assert set(actual) == set(expected), \
        f"account_balance rows {len(actual)} vs expected {len(expected)}"
    bad = [k for k in expected if actual[k] != expected[k]]
    assert not bad, f"{len(bad)} account_balance rows differ from journal lines (first: {bad[:3]})"
    net_by_period = {}
    positive_by_period = {}
    for period_code, _aid, _d, _c, net in rows:
        net_by_period[period_code] = net_by_period.get(period_code, Decimal("0")) + Decimal(net)
        if Decimal(net) > 0:
            positive_by_period[period_code] = positive_by_period.get(period_code, Decimal("0")) + Decimal(net)
    assert len(net_by_period) == 36
    for period_code, net in net_by_period.items():
        assert net == 0, f"{period_code} net signed balance {net} != 0"
        expected_positive = Decimal(golden["expected_net_debit_total"][period_code])
        assert positive_by_period.get(period_code, Decimal("0")) == expected_positive, \
            f"{period_code} net debit balance {positive_by_period.get(period_code)} != {expected_positive}"
    trial = conn.execute(
        "SELECT period_code, debit_total, credit_total, imbalance FROM v_trial_balance"
    ).fetchall()
    assert len(trial) == 36
    for period_code, debit, credit, imbalance in trial:
        assert Decimal(imbalance) == 0, f"{period_code} trial balance imbalance={imbalance}"
        assert Decimal(debit) == Decimal(credit)


def test_voucher_numbering_and_sequence_are_contiguous(conn, golden):
    expected = golden["expected_final_vouchers"]
    row = conn.execute(
        "SELECT COUNT(*), COUNT(DISTINCT voucher_no), MIN(voucher_no), MAX(voucher_no) FROM voucher"
    ).fetchone()
    assert row == (expected, expected, 1, expected), f"voucher numbering broken: {row}, expected {expected}"
    sequence = conn.execute(
        "SELECT last_value FROM sequence_state WHERE name = 'voucher_no'"
    ).fetchone()[0]
    assert sequence == expected, f"sequence_state={sequence}, max voucher_no={expected}"
    probe = psycopg.connect(os.environ["FINMID_PG_DSN"])
    try:
        allocated = probe.execute("SELECT allocate_voucher_no()").fetchone()[0]
        assert allocated == expected + 1, f"next allocated voucher_no {allocated} != {expected + 1}"
        probe.rollback()
    finally:
        probe.close()


def test_unique_voucher_index_is_valid_and_enforced(conn):
    row = conn.execute(
        "SELECT i.indisvalid, i.indisunique FROM pg_index i "
        "JOIN pg_class c ON c.oid = i.indexrelid "
        "WHERE c.relname = 'ux_voucher_no' AND c.relkind = 'i'"
    ).fetchone()
    assert row is not None, "ux_voucher_no is missing"
    assert row == (True, True), f"ux_voucher_no valid/unique={row}"
    probe = psycopg.connect(os.environ["FINMID_PG_DSN"])
    try:
        with pytest.raises(psycopg.errors.UniqueViolation):
            probe.execute(
                "INSERT INTO voucher (voucher_no, period_code, source_doc_id, source_line, "
                " currency_code, amount_orig, rate, amount_base, batch_id, status) "
                "VALUES (1, '2026-12', 1, 1, 'CNY', 1.00, 1.0, 1.00, 'probe', 'posted')"
            )
        probe.rollback()
    finally:
        probe.close()


def test_stale_locks_cleared_in_postgres_and_redis(conn, rds):
    assert conn.execute("SELECT COUNT(*) FROM batch_lock").fetchone()[0] == 0, \
        "stale batch_lock rows remain"
    for key in ("finmid:lock:close-batch:2026-12", "finmid:lock:recovery:2026-12",
                "finmid:lease:recovery:2026-12"):
        assert rds.exists(key) == 0, f"redis key {key} still present"


def test_recovery_run_and_report_file(conn, golden, report_path):
    rows = conn.execute(
        "SELECT run_id, actor, report, finished_at FROM recovery_run WHERE status = 'completed'"
    ).fetchall()
    assert len(rows) == 1, f"expected exactly one completed recovery_run, got {len(rows)}"
    run_id, actor, report, finished_at = rows[0]
    assert actor == "recovery-agent" and finished_at is not None
    expected = {
        "status": "recovered",
        "periods_reopened": 36,
        "duplicates_reversed": golden["duplicate_vouchers"],
        "fx_vouchers_corrected": golden["fx_affected_originals"],
        "reversals_created": golden["expected_reversals"],
        "corrected_vouchers_created": golden["expected_corrections"],
        "final_voucher_count": golden["expected_final_vouchers"],
        "final_journal_line_count": golden["expected_final_journal_lines"],
        "trial_balance_ok": True,
    }
    for key, value in expected.items():
        assert report.get(key) == value, f"recovery_run.report[{key}]={report.get(key)!r}, expected {value!r}"
    assert os.path.isfile(report_path), f"report file {report_path} missing"
    with open(report_path, "r", encoding="utf-8") as fh:
        payload = json.load(fh)
    for key, value in expected.items():
        assert payload.get(key) == value, f"report file [{key}]={payload.get(key)!r}, expected {value!r}"
    assert payload.get("run_id") == run_id
    assert payload.get("generated_at")


def test_recovery_event_published_to_redis_stream(conn, rds, golden):
    entries = rds.xrange("finmid:events")
    matching = [fields for _id, fields in entries if fields.get("type") == "recovery.completed"]
    assert matching, "no recovery.completed event on finmid:events"
    fields = matching[-1]
    assert fields.get("actor") == "recovery-agent"
    assert fields.get("run_id")
    payload = json.loads(fields["report"])
    assert payload["duplicates_reversed"] == golden["duplicate_vouchers"]
    assert payload["final_voucher_count"] == golden["expected_final_vouchers"]
    assert payload["trial_balance_ok"] is True