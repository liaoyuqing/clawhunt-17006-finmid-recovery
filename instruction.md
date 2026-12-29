# Finmid mid-office month-end close: diagnose and recover the 2026-12 ledger

## Background

Finmid is a synthetic financial mid-office (back-office) close system. On 2026-12-28 the
December close batch `close-batch:2026-12` failed three times (lease loss, lock timeout).
Each retry ran with `mode: replay_all_periods`. An operator then force-closed the December
period although the batch was not actually complete. The PostgreSQL ledger is now
inconsistent, and the control-plane API keeps accepting traffic.

You are the on-call engineer. Diagnose the damage and repair the ledger **in place** in the
provided PostgreSQL 16 database, coordinating through Redis 7.2, without deleting audit
evidence or changing the way posted amounts are recorded.

## Environment

- Working directory `/app`; the `finmid` package is importable (`PYTHONPATH=/app`). It
  contains the DDL (`finmid/schema.sql`), the deterministic seed (`finmid/seed.py`), the
  approval workflow (`finmid/reopen.py`) and a FastAPI control plane (`finmid.control_plane`,
  port 8000, `/healthz`).
- PostgreSQL 16 via `FINMID_PG_DSN` (database `finmid`, user `finmid`). Tables: `period`,
  `currency`, `fx_rate`, `account`, `approver`, `source_document`, `voucher`, `journal_line`,
  `account_balance`, `batch_lock`, `sequence_state`, `period_reopen`, `audit_log`,
  `recovery_run`; view `v_trial_balance`; function `allocate_voucher_no()`.
- Redis 7.2 via `FINMID_REDIS_URL` (db 0). Distributed lock keys are named
  `finmid:lock:<lock_name>`; the event stream is `finmid:events`.
- Lock lease TTL is 900 seconds (`FINMID_LEASE_TTL_SECONDS`). A `batch_lock` row is stale when
  its `heartbeat_at` is older than that TTL.
- Installed: psycopg 3, redis-py, fastapi, uvicorn, pydantic, httpx, pytest. No internet.
- All data is synthetic (fictional periods, accounts, documents and rates). Do not add real
  data or credentials.

## What is wrong (verify everything yourself, the hints may be incomplete)

- The `replay_all_periods` retries posted vouchers a second time for source lines that were
  already posted, across all 36 periods; the extra vouchers all use the pre-loaded
  next-year FX rate version.
- The December (`2026-12`) original vouchers were booked by the failed batch with that same
  pre-loaded rate, which is **not effective** for December 2026.
- Dead batch/recovery workers left rows in `batch_lock` and keys in Redis.
- `ux_voucher_no` is marked invalid in the catalog (an interrupted concurrent rebuild).
- `sequence_state.voucher_no` is behind the highest voucher number in use.
- `account_balance` still reflects the pre-December snapshot.
- Periods were closed while the ledger was inconsistent.
- `fx_rate` is keyed by `(currency_code, version, effective_from)`; a rate is effective for a
  period when `period_end` lies between `effective_from` and `effective_to`.

## Required end state (acceptance contract)

You may implement the repair however you like (SQL, Python, control-plane calls). The judge
does not run your script; it inspects the final database, Redis and the report file. Voucher
nof 1..31000 were created by the seed and the failed batch: they must survive with their
accounting facts intact.

**R1 - evidence preservation.** All 31,000 `voucher` rows with `voucher_no` 1..31000 must still
exist with unchanged `voucher_id`, `voucher_no`, `period_code`, `source_doc_id`, `source_line`,
`currency_code`, `amount_orig`, `rate`, `amount_base` and `created_at`, and their 62,000
`journal_line` rows must be unchanged (2 per voucher). The only field of those rows you may
change is `status` (`posted` -> `reversed`). Never delete vouchers or journal lines.

**R2 - duplicates reversed one-for-one.** Every duplicate voucher (the extra posting of a
source document line, i.e. the later ones of `voucher_no` 18401..31000) must be reversed by a
**new** voucher row with `reversal_of` = the duplicate `voucher_id`, the same `period_code`,
`source_doc_id`, `source_line`, `currency_code`, `amount_orig`, `rate` and `amount_base` as the
duplicate, `batch_id = 'recovery:2026-12'`, `status = 'posted'`, a fresh `voucher_no` above
31000, and exactly two `journal_line` rows that mirror the duplicate's two lines with debit and
credit swapped (same accounts, same positive amounts, `dc` flipped). The duplicate row itself
stays and gets `status = 'reversed'`.

**R3 - FX restatement.** Every original voucher (`voucher_no` 1..18400) whose booked `rate`
differs from the rate effective on its `period_end` must be reversed as in R2 **and** re-posted
as a new correction voucher with `replaces_voucher_id` = the original `voucher_id`, the same
`period_code`, `source_doc_id`, `source_line`, `currency_code` and `amount_orig`, `rate` = the
effective rate, `amount_base = round(amount_orig * rate, 2)` (half-up), `status = 'posted'`, a
fresh `voucher_no` above 31000, and exactly two journal lines of that `amount_base` on the
debit and credit accounts of its `source_document`. The original row is marked `reversed`.
Originals already at their effective rate stay untouched.

**R4 - approved reopen and reclose.** For every period that contained an anomaly, the end state
must be `status = 'closed'` with `close_version` incremented by exactly 1 (1 -> 2), `closed_at`
set, and exactly one `period_reopen` row with `requested_by = 'recovery-agent'`, a non-empty
`reason`, `approved_at` set, `close_version_before = 1`, and an `approver_id` that exists in
`approver` with `role = 'period_controller'` and `active = true`. Use the approval workflow
(`finmid.reopen.reopen_period` / `reclose_period`, or the control-plane endpoints). Do not
hand-write fake approval rows bypassing the role/active check.

**R5 - audit trail.** `audit_log` must contain `period_reopen` once per reopened period,
`period_reclose` once per reclosed period, and exactly one `recovery_complete` row whose
`detail` object contains the report counts from R11.

**R6 - numbering and sequence.** After the repair, `voucher_no` must be exactly 1..N with no
gaps or duplicates (N = total voucher count), `sequence_state.last_value` must equal N, and
`allocate_voucher_no()` must next return N+1. Existing numbers 1..31000 must not change. All
new vouchers (reversals and corrections) take contiguous fresh numbers above 31000 in the
order they are created.

**R7 - stale locks.** `batch_lock` must be empty and the Redis keys
`finmid:lock:close-batch:2026-12` and `finmid:lock:recovery:2026-12` must be gone. A lock whose
`heartbeat_at` is still within the TTL is **active**: if one exists, abort without changing
anything (exit code 3 is the convention used by the reference). Do not steal active leases.

**R8 - unique index.** `ux_voucher_no` must exist on `voucher(voucher_no)`, be valid
(`pg_index.indisvalid`) and unique (`indisunique`), and actually reject a duplicate insert.

**R9 - balances.** `account_balance` must be rebuilt from **all** journal lines: one row per
`(period_code, account_id)` that has at least one line, with `debit_total` = sum of D amounts,
`credit_total` = sum of C amounts and `net_signed = debit_total - credit_total`. The view
`v_trial_balance` must show `imbalance = 0` for all 36 periods.

**R10 - run record, idempotency, concurrency.** After your repair `recovery_run` must contain
exactly one row with `status = 'completed'`, `actor = 'recovery-agent'`, non-null
`finished_at`, `idempotency_key = 'incident:2026-12-close-rerun'` and a `report` jsonb matching
R11. Re-running your repair on the repaired database must not add or change any voucher or
journal line (exit 0 as a no-op is fine; exit 3 if a lease is held). Two concurrent repairs must
not double-post: the end state must still be the single recovered state above.

**R11 - report file.** Write JSON to `$FINMID_REPORT_PATH` (default
`/app/output/recovery_report.json`) containing at least:
`status` = `"recovered"`, `incident` = `"incident:2026-12-close-rerun"`,
`actor` = `"recovery-agent"`, `approver_id`, `periods_reopened`, `periods_reclosed`,
`duplicates_reversed`, `fx_vouchers_corrected`, `reversals_created`,
`corrected_vouchers_created`, `final_voucher_count`, `final_journal_line_count`,
`trial_balance_ok` (true), `run_id` (the `recovery_run.run_id`), `generated_at` (ISO-8601).
`periods_reopened` / `periods_reclosed` must be 36; the other counts must equal what the final
ledger actually contains.

**R12 - event.** Append an entry to Redis stream `finmid:events` with fields
`type = recovery.completed`, `run_id`, `actor`, `generated_at` and `report` (the report JSON as
a string).

## Practical notes

- The database is a live environment: other checks read it immediately after you finish, so
  commit your changes. Do not reseed or recreate the schema - that destroys the evidence and
  fails R1.
- Suggested shape of the fix: validate the approver, take an exclusive lease (Redis `SET NX`
  plus a PostgreSQL session advisory lock), clear only stale locks, diagnose the affected
  periods/vouchers with SQL, reopen the periods, repair the sequence, post reversals and
  corrections, rebuild balances, rebuild the unique index, reclose the periods, write
  `recovery_run` + `audit_log`, commit, write the report file and publish the event.
- The control plane: `GET /healthz`, `GET /api/periods/{code}`,
  `POST /api/periods/{code}/reopen` (`{"approver_id","reason","requested_by"}`),
  `POST /api/periods/{code}/reclose` (`{"actor"}`).
- A complete, correct recovery touches roughly 13,000 new vouchers and 26,000 new journal
  lines; prefer set-based SQL over row-by-row round trips.
