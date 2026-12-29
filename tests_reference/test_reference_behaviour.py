"""Reference-behaviour tests: idempotency, concurrency, lock safety, approvals.

These exercise the reference solution CLI directly in scratch databases. They
are NOT part of the judge gate (tests/); they document and verify the
operational guarantees promised for the reference fix.
"""
import json
import subprocess
import sys

import psycopg
import pytest
import redis

from conftest import REDIS_URL, SCRIPT, golden, query, recovery_cmd, run_recovery

LEASE_KEY = "finmid:lease:recovery:2026-12"


def test_second_run_is_a_noop(fresh_db, golden):
    first = run_recovery(fresh_db)
    assert first.returncode == 0, first.stdout + first.stderr
    assert first.returncode == 0, first.stdout + first.stderr
    before = query(fresh_db["dsn"],
                   "SELECT COUNT(*), COUNT(*) FILTER (WHERE status = 'reversed'), "
                   "       COALESCE(SUM(amount_base), 0) FROM voucher")[0]
    assert before[0] == golden["expected_final_vouchers"]
    lines_before = query(fresh_db["dsn"], "SELECT COUNT(*) FROM journal_line")[0][0]
    second = run_recovery(fresh_db)
    assert second.returncode == 0, second.stdout + second.stderr
    after = query(fresh_db["dsn"],
                  "SELECT COUNT(*), COUNT(*) FILTER (WHERE status = 'reversed'), "
                  "       COALESCE(SUM(amount_base), 0) FROM voucher")[0]
    lines_after = query(fresh_db["dsn"], "SELECT COUNT(*) FROM journal_line")[0][0]
    assert after == before, f"second run changed vouchers: {before} -> {after}"
    assert lines_after == lines_before, "second run changed journal lines"
    completed = query(fresh_db["dsn"],
                      "SELECT COUNT(*) FROM recovery_run WHERE status = 'completed'")[0][0]
    assert completed == 1, f"completed recovery_run rows = {completed}"
    assert fresh_db["report"].is_file()


def test_concurrent_runs_have_a_single_winner(fresh_db, golden):
    procs = [subprocess.Popen(recovery_cmd(fresh_db), env=fresh_db["env"],
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
             for _ in range(2)]
    outputs = [proc.communicate(timeout=300)[0] for proc in procs]
    codes = sorted(proc.returncode for proc in procs)
    assert codes == [0, 3], f"expected one winner and one lock refusal, got {codes}: {outputs}"
    vouchers = query(fresh_db["dsn"], "SELECT COUNT(*) FROM voucher")[0][0]
    reversals = query(fresh_db["dsn"],
                      "SELECT COUNT(*) FROM voucher WHERE reversal_of IS NOT NULL")[0][0]
    assert vouchers == golden["expected_final_vouchers"], f"vouchers={vouchers}"
    assert reversals == golden["expected_reversals"], f"reversals={reversals}"
    completed = query(fresh_db["dsn"],
                      "SELECT COUNT(*) FROM recovery_run WHERE status = 'completed'")[0][0]
    assert completed == 1


def test_active_batch_lock_is_not_stolen(fresh_db):
    with psycopg.connect(fresh_db["dsn"], autocommit=True) as conn:
        conn.execute("UPDATE batch_lock SET heartbeat_at = now() "
                     "WHERE lock_name = 'close-batch:2026-12'")
    result = run_recovery(fresh_db)
    assert result.returncode == 3, result.stdout + result.stderr
    assert query(fresh_db["dsn"], "SELECT COUNT(*) FROM voucher")[0][0] == 31000
    assert query(fresh_db["dsn"], "SELECT COUNT(*) FROM recovery_run")[0][0] == 0
    assert query(fresh_db["dsn"],
                 "SELECT COUNT(*) FROM period WHERE status = 'closed'")[0][0] == 36
    with psycopg.connect(fresh_db["dsn"], autocommit=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM batch_lock")[0][0] == 2


def test_lease_is_exclusive_and_released_with_event(fresh_db):
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    client.set(LEASE_KEY, "someone-else", ex=600)
    blocked = run_recovery(fresh_db)
    assert blocked.returncode == 3, blocked.stdout + blocked.stderr
    assert query(fresh_db["dsn"], "SELECT COUNT(*) FROM voucher")[0][0] == 31000
    client.delete(LEASE_KEY)
    ok = run_recovery(fresh_db)
    assert ok.returncode == 0, ok.stdout + ok.stderr
    assert client.exists(LEASE_KEY) == 0, "lease key was not released"
    entries = client.xrange("finmid:events")
    types = [fields.get("type") for _id, fields in entries]
    assert "recovery.completed" in types, types
    payload_fields = [fields for _id, fields in entries if fields.get("type") == "recovery.completed"][-1]
    payload = json.loads(payload_fields["report"])
    assert payload["trial_balance_ok"] is True
    client.close()


def test_inactive_or_non_controller_approver_is_rejected(fresh_db):
    for approver in ("A002", "A003", "A999"):
        result = run_recovery(fresh_db, ["--approver", approver])
        assert result.returncode == 2, f"{approver}: {result.returncode} {result.stdout}"
        assert query(fresh_db["dsn"], "SELECT COUNT(*) FROM voucher")[0][0] == 31000
        assert query(fresh_db["dsn"], "SELECT COUNT(*) FROM period_reopen")[0][0] == 0
        assert query(fresh_db["dsn"], "SELECT COUNT(*) FROM recovery_run")[0][0] == 0
