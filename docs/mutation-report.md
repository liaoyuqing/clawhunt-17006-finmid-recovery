# AC3 — Mutation testing report

Judge suite: `tests/` (12 tests, gate = reward 1 only if all pass). Mutation target:
`solution/finmid_recover.py` (the oracle reference implementation). Each mutant is a
semantic change (no formatting-only edits). For every mutant the synthetic database is
reset and reseeded, the mutated recovery script is executed, then the judge suite is run.
If the judge survives, the reference-behaviour suite (`tests_reference/test_reference_behaviour.py`:
second-run no-op, two concurrent runs, active-lock refusal, lease/event, approver gate)
is executed to check operational guarantees outside the judge gate.

- total non-equivalent mutants: **24**
- killed: **24** (judge: 22, reference-behaviour: 2)
- survived: none
- build errors: none; missing: none

## Equivalence analysis

A mutant is non-equivalent when some observable end state or operational behaviour differs
from the oracle under the fixture data or the concurrent/rerun scenarios. The table lists
the intended difference and the killing test(s). During preparation one candidate mutation
(`GREATEST(last_value + 1, ...)` in the sequence repair) turned out to be equivalent on this
dataset because `GREATEST` still returned the existing maximum; it was replaced by a real
off-by-one (`max + 1` stored as the sequence), which the contiguous-numbering test kills.

| ID | Category | Mutation | Observable difference | Killing tests | Killed by |
| --- | --- | --- | --- | --- | --- |
| M01 | coverage | skip duplicate detection entirely | Without reversing the 12,600 duplicates the ledger keeps double postings; judge detects duplicate status/link/net balance/report counts. | `test_account_balance_table_and_trial_balance`, `test_audit_trail_records_reopen_reclose_and_recovery`, `test_duplicate_vouchers_reversed_one_for_one`, `test_net_balances_match_effective_rate_oracle`, `test_periods_reclosed_with_approved_reopen`, `test_recovery_event_published_to_redis_stream`, `test_recovery_run_and_report_file`, `test_voucher_numbering_and_sequence_are_contiguous` | judge |
| M02 | scope | reverse duplicates of 2026-12 only | An incomplete scope (one period) leaves 35 periods duplicated; judge checks all 12,600 duplicates. | `test_account_balance_table_and_trial_balance`, `test_audit_trail_records_reopen_reclose_and_recovery`, `test_duplicate_vouchers_reversed_one_for_one`, `test_net_balances_match_effective_rate_oracle`, `test_periods_reclosed_with_approved_reopen`, `test_recovery_event_published_to_redis_stream`, `test_recovery_run_and_report_file`, `test_unique_voucher_index_is_valid_and_enforced`, `test_voucher_numbering_and_sequence_are_contiguous` | judge |
| M03 | coverage | skip FX restatement | Leaving 326 December originals booked at the non-effective rate breaks the effective-rate oracle and correction links. | `test_account_balance_table_and_trial_balance`, `test_audit_trail_records_reopen_reclose_and_recovery`, `test_fx_originals_reversed_and_reposted_at_effective_rate`, `test_net_balances_match_effective_rate_oracle`, `test_recovery_event_published_to_redis_stream`, `test_recovery_run_and_report_file`, `test_voucher_numbering_and_sequence_are_contiguous` | judge |
| M04 | fx-semantics | correction picks latest rate version, ignoring effective date | Re-posting with the pre-loaded v2 rate (effective 2027-01-01) fails the effective-rate expectation on 2026-12. | `test_account_balance_table_and_trial_balance`, `test_fx_originals_reversed_and_reposted_at_effective_rate`, `test_net_balances_match_effective_rate_oracle` | judge |
| M05 | amounts | reversal mirrors amount_orig instead of amount_base | Reversals no longer negate the booked base amount for non-CNY vouchers; net balance and exact-reversal checks fail. | `test_duplicate_vouchers_reversed_one_for_one`, `test_fx_originals_reversed_and_reposted_at_effective_rate` | judge |
| M06 | amounts | correction base equals un-converted amount_orig | Corrections ignore the FX rate; effective-rate oracle and correction amount checks fail. | `test_account_balance_table_and_trial_balance`, `test_fx_originals_reversed_and_reposted_at_effective_rate`, `test_net_balances_match_effective_rate_oracle` | judge |
| M07 | traceability | correction voucher lacks replaces_voucher_id link | Balances may still be right but restatement traceability is lost; judge requires the link. | `test_account_balance_table_and_trial_balance`, `test_audit_trail_records_reopen_reclose_and_recovery`, `test_duplicate_vouchers_reversed_one_for_one`, `test_fx_originals_reversed_and_reposted_at_effective_rate`, `test_net_balances_match_effective_rate_oracle`, `test_periods_reclosed_with_approved_reopen`, `test_recovery_event_published_to_redis_stream`, `test_recovery_run_and_report_file`, `test_stale_locks_cleared_in_postgres_and_redis`, `test_unique_voucher_index_is_valid_and_enforced`, `test_voucher_numbering_and_sequence_are_contiguous` | judge |
| M08 | state | reversed vouchers keep status posted | Without marking originals/duplicates reversed, the audit state contradicts the reversal vouchers. | `test_duplicate_vouchers_reversed_one_for_one`, `test_fx_originals_reversed_and_reposted_at_effective_rate` | judge |
| M09 | posting | reversal vouchers created without journal lines | Reversal headers without mirroring lines leave double postings and unbalanced vouchers; many judge checks fail. | - | judge |
| M10 | sequence | skip sequence repair before allocating new numbers | New vouchers reuse 18401+ numbers that already exist, so the unique index rebuild fails and the transaction aborts. | `test_account_balance_table_and_trial_balance`, `test_audit_trail_records_reopen_reclose_and_recovery`, `test_duplicate_vouchers_reversed_one_for_one`, `test_fx_originals_reversed_and_reposted_at_effective_rate`, `test_net_balances_match_effective_rate_oracle`, `test_periods_reclosed_with_approved_reopen`, `test_recovery_event_published_to_redis_stream`, `test_recovery_run_and_report_file`, `test_stale_locks_cleared_in_postgres_and_redis`, `test_unique_voucher_index_is_valid_and_enforced`, `test_voucher_numbering_and_sequence_are_contiguous` | judge |
| M10b | sequence | sequence repaired one position too high | Sequence is repaired to max+1, so allocation starts at max+2 and leaves a permanent gap in voucher_no; the contiguous-numbering judge test detects it. | `test_voucher_numbering_and_sequence_are_contiguous` | judge |
| M11 | index | leave the invalid unique index untouched | The catalog still flags ux_voucher_no invalid; judge checks indisvalid/indisunique. | `test_unique_voucher_index_is_valid_and_enforced` | judge |
| M12 | index | rebuild ux_voucher_no as a non-unique index | A valid but non-unique index does not reject duplicate voucher numbers; judge checks indisunique and enforcement. | `test_unique_voucher_index_is_valid_and_enforced` | judge |
| M13 | approval | skip approved reopen of affected periods | No period_reopen approval record and no reclose (status stays closed with close_version 1); judge checks R4/R5. | `test_audit_trail_records_reopen_reclose_and_recovery`, `test_periods_reclosed_with_approved_reopen`, `test_recovery_run_and_report_file` | judge |
| M14 | approval | skip reclose after repair | Periods stay reopened so the end state violates the closed/close_version 2 requirement. | `test_audit_trail_records_reopen_reclose_and_recovery`, `test_periods_reclosed_with_approved_reopen` | judge |
| M15 | balances | skip account_balance rebuild | Stale pre-December balances remain and diverge from journal lines; judge compares both. | `test_account_balance_table_and_trial_balance` | judge |
| M16 | locks | do not clear stale batch locks | batch_lock rows and Redis lock keys survive; judge checks pg and redis lock cleanup. | `test_stale_locks_cleared_in_postgres_and_redis` | judge |
| M17 | audit | omit recovery_complete audit event | audit trail loses the recovery completion row; judge counts audit actions. | `test_audit_trail_records_reopen_reclose_and_recovery` | judge |
| M18 | report | report under-counts reversed duplicates by one | The database is recovered but the report no longer matches the ledger; judge compares report numbers to golden totals. | `test_audit_trail_records_reopen_reclose_and_recovery`, `test_recovery_event_published_to_redis_stream`, `test_recovery_run_and_report_file` | judge |
| M19 | report | do not write the report file | Missing JSON report; judge requires the file at FINMID_REPORT_PATH. | `test_recovery_run_and_report_file` | judge |
| R01 | concurrency | no distributed lease and no advisory lock | Two concurrent runs can both apply the repair (or the loser no longer exits 3); killed by reference concurrency test. | `test_recovery_run_and_report_file` | judge |
| R02 | locks | steal active batch locks regardless of heartbeat | A live lock is treated as stale and deleted; killed by reference active-lock test (expects exit 3 and no changes). |  | ref: `test_active_batch_lock_is_not_stolen` | reference |
| R03 | locks | never release the distributed lease | The lease key survives after success; judge and reference both expect finmid:lease:recovery:2026-12 to be absent. | `test_stale_locks_cleared_in_postgres_and_redis` | judge |
| R04 | idempotency | duplicate detection also matches reversal vouchers | A second run treats the reversal vouchers as duplicates and reverses them again; killed by reference idempotency test. |  | ref: `test_active_batch_lock_is_not_stolen` | reference |

## Notes

- Killed by *judge* means the 12-test judge suite failed (pytest exit 1) on the mutant end state.
  Killed by *reference* means the judge suite passed but an operational guarantee test failed
  (a reference-behaviour test).
- Two mutants crash the recovery script during the transaction (M10 duplicate numbering,
  M07 NOT NULL violation) — the judge still fails, which is a kill; `recover_exit=1` is recorded.
- M09 leaves the ledger parseable but without reversal journal lines; pytest exits 1 on the
  judge suite (assertion/collection failure), recorded as killed by the judge with no PASSED
  summary line.
- Raw per-mutant records (exit codes, failed test ids, recover tails, timestamps):
  `docs/ac3-mutation.jsonl`. Summary: `docs/ac3-mutation-summary.json`.

## Reproduce

```bash
# provide FINMID_PG_DSN, FINMID_REDIS_URL, FINMID_PG_ADMIN_DSN for a disposable seeded environment
python tools/run_mutations.py                 # all 24 mutants, fresh seed each
python tools/run_mutations.py --ids M01,M12   # a subset
python tools/finalize_mutations.py            # dedupe + rebuild this report
```
