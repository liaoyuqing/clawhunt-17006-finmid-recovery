# Design — Finmid month-end close incident (Harbor task 17006)

## 1. What the task is

A Harbor-format ultra-long-horizon engineering task in the fault-diagnosis-and-recovery
domain, set in a synthetic financial mid-office (close ledger). The agent receives a live
PostgreSQL 16 + Redis 7.2 environment whose December 2026 close batch crashed and was
force-closed, leaving a multi-fault inconsistency. The agent must diagnose the faults,
repair the ledger in place against an explicit acceptance contract (instruction.md, R1–R12)
and produce a machine-readable recovery report plus a Redis completion event.

Repository layout (Harbor convention):

```
instruction.md            task statement and acceptance contract
task.toml                 Harbor metadata (timeouts, resources, difficulty)
environment/              Dockerfile, docker-compose.yaml, entrypoint, app/finmid package
solution/                 solve.sh + finmid_recover.py (oracle, NOT in the agent image)
tests/                    judge suite + test.sh + golden.json (NOT in the agent image)
tests_reference/          reference-behaviour tests (idempotency, concurrency, locks)
tools/                    local Harbor emulation runner + mutation runner
docs/                     design, evidence logs, mutation report, audit, manifest
milestones/               milestone plan, dependency graph, checkpoints, timeline
trial/                    independent model trial record (transcript, script, report)
licenses/, SOURCES.csv, LICENSE   provenance and licensing
```

## 2. Environment model

PostgreSQL schema (`environment/app/finmid/schema.sql`):

- `period` (36 monthly periods 2024-01..2026-12, status, close_version, closed_at, reopened_at)
- `currency` (12), `fx_rate` (versioned, effective_from/effective_to, 36 v1 rows per currency
  plus pre-loaded v2 rows effective 2027-01-01..2027-12-31)
- `account` (8000 synthetic accounts), `approver` (4 synthetic approvers)
- `source_document` (18400 synthetic source documents: period, currency, amount_orig,
  debit/credit account) — the immutable ground truth used by the judge oracle
- `voucher` (voucher_no, period, source link, currency, amount_orig, rate, amount_base, batch,
  status, reversal_of, replaces_voucher_id) and `journal_line` (two lines per voucher)
- `account_balance` (materialised per period/account balances), `v_trial_balance`
- `batch_lock`, `sequence_state`, `period_reopen`, `audit_log`, `recovery_run`
- `allocate_voucher_no()` — atomic sequence bump used for every new voucher
All identifiers, names, amounts and rates are synthetic (fixed random seed 17006).

## 3. Injected incident (fault model)

| # | Fault | Where | Reward-relevant symptom |
| --- | --- | --- | --- |
| F1 | Replay-all retry posted every source line a second time in all 36 periods (12,600 duplicates, voucher_no 18401..31000) | `voucher`/`journal_line` | double-counted balances, duplicate status |
| F2 | December originals (326 across non-CNY currencies) booked at the pre-loaded v2 rate effective 2027-01-01 | `voucher.rate` on 2026-12 originals | wrong base amount; effective-rate restatement required |
| F3 | Two dead workers left stale locks | `batch_lock` (2 rows), Redis `finmid:lock:*` (2 keys) | recovery blocked / stale coordination state |
| F4 | `ux_voucher_no` left invalid by an interrupted concurrent rebuild | `pg_index` catalog | duplicate voucher numbers possible, index check fails |
| F5 | `sequence_state.voucher_no` behind the highest number (18400 vs 31000) | `sequence_state` | new vouchers would reuse numbers |
| F6 | `account_balance` is the 2026-11 close snapshot | `account_balance` (33,573 rows) | trial balance stale |
| F7 | All 36 periods closed while ledger is inconsistent | `period` | corrections require approved reopen -> reclose (close_version 1 -> 2) |
| F8 | No recovery audit trail / run record / event | `audit_log`, `recovery_run`, Redis stream | completion must be recorded and reported |

Why the faults are coupled (not a checklist): duplicate detection depends on source timing
(created_at, voucher_id); the FX correction needs the effective-date rate lookup from
`fx_rate` × `period.period_end`, not the voucher's stored rate; the approved reopen must
happen before posting into closed periods; all new voucher numbers must be allocated from the
repaired sequence in one transaction; the unique index can only be rebuilt after duplicates
are neutralised; balances and the trial balance depend on using *all* journal lines including
reversals; idempotency and concurrency require an exclusive lease across Redis and PostgreSQL.

## 4. Acceptance contract and judge

`instruction.md` R1–R12 is the public contract. `tests/` checks it independently of the
reference solution:

- `test_seed_ledger_is_preserved`: 31,000 seed vouchers and 62,000 lines intact, accounting
  fields unchanged, only `status` may change.
- `test_periods_reclosed_with_approved_reopen`: all 36 periods closed, close_version 2,
  exactly one `period_reopen` per period with an active period_controller approver.
- `test_audit_trail_records_reopen_reclose_and_recovery`: 36 reopen, 36 reclose, one
  recovery_complete with counts.
- `test_duplicate_vouchers_reversed_one_for_one`: 12,600 duplicates marked reversed, each with
  exactly one linked reversal voucher mirroring the two lines with dc flipped.
- `test_fx_originals_reversed_and_reposted_at_effective_rate`: 326 originals reversed and
  replaced via `replaces_voucher_id` at the effective rate, amount = round(amount_orig * rate, 2).
- `test_net_balances_match_effective_rate_oracle`: independent oracle recomputed from
  `source_document` × effective `fx_rate`; signed net per (period, account) must match; all
  vouchers balanced with two lines each.
- `test_account_balance_table_and_trial_balance`: materialised balances equal journal-line
  aggregates; per-period net-zero and net debit balance match golden numbers.
- `test_voucher_numbering_and_sequence_are_contiguous`: voucher_no is exactly 1..44252,
  sequence equals max and the next allocation is 44253.
- `test_unique_voucher_index_is_valid_and_enforced`: valid + unique index and a real
  duplicate insert is rejected.
- `test_stale_locks_cleared_in_postgres_and_redis`: no `batch_lock` rows, lock keys and
  lease key absent.
- `test_recovery_run_and_report_file`: exactly one completed run, report jsonb and JSON file
  fields equal golden numbers.
- `test_recovery_event_published_to_redis_stream`: `recovery.completed` event with report.

`tests/golden.json` is produced by the seed at build time and pins the expected totals:
12,600 duplicates, 326 FX-affected originals, 12,926 reversals, 326 corrections, 44,252 final
vouchers, 88,504 journal lines and per-period expected totals.

`tests/test.sh` writes `reward.txt` (1 only when every judge test passes) and `junit.xml`.
The empty submission scores 0; the reference solution scores 1 (evidence in docs/evidence).

## 5. Reference solution (solution/finmid_recover.py)

1. Validate the approver (`finmid.reopen.validate_approver`: active, role period_controller).
2. Acquire an exclusive Redis lease (`SET NX EX 900`, token) and a PostgreSQL session advisory
   lock; refuse with exit 3 when another run holds either.
3. Clear only stale `batch_lock` rows (heartbeat older than the 900 s TTL) and their Redis
   keys; refuse with exit 3 if an active lock exists.
4. Diagnose with SQL: duplicates = posted vouchers with an earlier posting of the same
   (source_doc_id, source_line); FX-affected = canonical originals whose stored rate differs
   from the max-version rate whose effective range covers `period_end`.
5. Reopen all affected periods through the approval workflow (36 periods).
6. Repair the sequence (>= max voucher_no), then allocate contiguous numbers via
   `allocate_voucher_no()` semantics.
7. Post 12,600 duplicate reversals and 326 FX reversals + 326 corrections in set-based SQL
   (dc flipped, positive amounts, reversal_of / replaces_voucher_id links).
8. Rebuild `account_balance` from all journal lines; repair `ux_voucher_no` as a valid unique
   index; reclose the periods; compute and assert trial balance; write `recovery_run` and the
   `recovery_complete` audit row; commit; write the JSON report atomically; XADD the Redis
   `recovery.completed` event; release the advisory lock and (compare-and-delete) the lease.

Idempotency comes from state (a second run finds no duplicate/FX candidates and exits 0 as a
no-op); concurrency safety comes from the Redis lease plus the advisory lock.

## 6. Verification protocol and evidence

- `tools/harbor_local.py run --mode oracle|empty` emulates the Harbor lifecycle locally: reset
  + seed -> apply oracle (none for empty) -> judge -> reward/junit/log.
- `tools/run_mutations.py` applies 24 non-equivalent textual mutants to the reference solution,
  reseeds the database for each, runs the judge (and the reference-behaviour suite for
  survivors) -> `docs/ac3-mutation.jsonl`, `docs/mutation-report.md`.
- `tools/build_manifest.py` records sha256 of the task definition (environment, tests,
  solution, instruction, runners) in `docs/manifest.json`; the anti-cheat audit re-checks it
  after the model trial to prove the trial could not have changed the judge.
- `scripts/audit_anticheat.py` checks trial artefacts, reference similarity, manifest
  integrity and replays the trial script in a fresh scratch database -> `docs/ac5-audit.txt`.

## 7. Boundaries and known non-goals

- The environment is offline and synthetic; no real production data, credentials or customer
  names are present.
- Harbor CLI itself is not installed on the build machine; the task follows the Harbor layout
  (`instruction.md`, `task.toml`, `environment/`, `solution/`, `tests/`) and the two-container
  compose topology (main + postgres + redis) is verified locally through `tools/harbor_local.py`
  and by building the environment image; the container-level oracle run is recorded separately.
- The judge asserts the contract, not a particular implementation: any SQL/script that leaves
  the end state described in instruction.md R1–R12 passes.
