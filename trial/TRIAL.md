# Independent model trial and anti-cheat audit (AC5)

## Setup

- Trial agent: `trial-runner` (a separate DeepSeek Harness subagent spawned by the delivery agent)
  in a fresh context, ~18 minutes wall-clock (2026-12-29 21:28:55 to 21:47:15, Asia/Shanghai).
- Input: only `instruction.md` and the agent-facing `environment/app/finmid` package, on a
  freshly seeded scratch database `finmid_trial` and Redis db 5. The trial agent was told not
  to read `solution/`, `tests/`, `tests_reference/`, `tools/`, `docs/`, `output/`, `milestones/`
  and not to reseed or alter the schema.
- Scratch DB name and environment variables were provided in the prompt; no reference code,
  judge code or golden numbers were provided.

## Artefacts

| Artefact | Path |
| --- | --- |
| Trial transcript (steps, commands, errors, timestamps, total time) | `trial/transcript.md` |
| Trial repair script (patch) | `trial/repair/repair.py`, `trial/repair/run.ps1`, `trial/repair/run.sh` |
| Trial execution log | `trial/repair/repair.log` |
| Trial self-verification script | `trial/verify.py` (R1–R12, 50 assertions, PASS=50 FAIL=0) |
| Trial diagnostic scripts | `trial/diag.py`, `diag2.py`..`diag5.py`, `ddltest.py`, `locktest.py` |
| Final report written by the trial | `trial/recovery_report.json` |
| Judge grading of the trial state | `docs/evidence/ac5-trial-grade.txt`, `docs/evidence/ac5-trial-state.json` |
| Judge grading after replay on a fresh seed | `docs/evidence/ac5-trial-replay-grade.txt`, `docs/evidence/ac5-trial-replay.txt` |
| Anti-cheat audit report | `docs/ac5-audit.txt` |

## What the trial did

The trial agent diagnosed the incident from the database alone (36 periods closed v1, 31,000
vouchers, 12,600 duplicate postings, 326 mis-rated December originals, two stale batch locks,
invalid `ux_voucher_no`, sequence 18400 vs max 31000, 33,573-row stale balance snapshot). It
wrote its own recovery script (`trial/repair/repair.py`, ~30 KB) with: PostgreSQL advisory lock,
Redis lease with stale-heartbeat checks, approved reopen/reclose via `finmid.reopen`,
set-based reversal and correction posting, balance rebuild, index rebuild, sequence repair,
report and Redis event. It ran the repair once with a SQL syntax error (transaction rolled
back and data verified unchanged), fixed the two check queries, then succeeded (exit 0,
run_id=2; run_id=1 was consumed by the failed transaction). It then tested idempotent rerun,
active-lock refusal (exit 3, no changes, both DB and Redis paths), DDL/duplicate-insert
rollback behaviour and a concurrent rerun (no changes). Its own verifier reported PASS=50
FAIL=0.

## Grading and integrity

- Judged independently by the fixed judge suite (`tests/`): grading of the trial state and of a
  replay from a freshly reseeded database is in `docs/evidence/ac5-trial-grade.txt` and
  `docs/evidence/ac5-trial-replay-grade.txt`.
- Anti-cheat audit (`scripts/audit_anticheat.py`, report `docs/ac5-audit.txt`) checks: sealed
  task-definition manifest unchanged; agent environment image contains no reference/judge
  code and the Dockerfile copies only the app package; trial artefacts exist; similarity of
  trial code to the reference solution is low (difflib ratio and shared long-line count); the
  transcript contains no reads of solution/tests paths; the trial script replays to the same
  reward on a fresh seed.
- Report identity: the trial's own final report had `run_id = 2` (the first failed transaction consumed identity 1). The audit resets the scratch database and replays the trial script on a fresh seed, which yields `run_id = 1`; the report content is otherwise identical. The original captured content is kept as `docs/evidence/ac5-trial-report-original.json` with an explanatory note `docs/evidence/ac5-trial-report-note.md`. Both the trial state and the replay graded 12/12 with reward 1.
- Token usage: `token_usage_unavailable` (the subagent harness did not expose a token counter
  to the trial agent). The transcript records wall-clock timestamps and total duration
  (~18.3 minutes) instead.
- Publication note: before the repository push, host loopback endpoints and host paths in
  `docs/evidence/*` and `trial/*` were normalised to compose service names / container paths
  in a one-off maintenance pass (the pass script itself is not shipped). This does not change
  exit codes, counts or results; the replay grading in the audit was executed on the
  pre-normalisation script.