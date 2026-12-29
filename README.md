# Finmid 2026-12 close incident — Harbor task (pid 17006)

A Harbor-format ultra-long-horizon **fault diagnosis and recovery** task in a synthetic
financial mid-office (month-end close ledger). The agent gets a live PostgreSQL 16 +
Redis 7.2 environment left inconsistent by a crashed/retried December close batch, must
diagnose coupled faults (duplicate postings, non-effective FX rates, stale locks, invalid
unique index, lagging sequence, stale balances, premature period close) and repair the
ledger in place against an explicit acceptance contract (instruction.md R1–R12).

All data is synthetic (seed 17006); no real company, person, voucher, rate or credential is
used.

## Result at a glance

| Check | Result | Evidence |
| --- | --- | --- |
| Deterministic seed | 36 periods, 12 currencies, 8,000 accounts, 18,400 source documents, 31,000 seed vouchers, 62,000 lines, 12,600 duplicates, 326 FX-affected originals | `tests/golden.json`, `docs/evidence/oracle-run.txt` |
| Reference solution (oracle) | solve exit **0**, judge exit **0**, reward **1**, **12/12** judge tests passed | `docs/evidence/oracle-run.txt`, `docs/evidence/oracle-run-summary.json` |
| Empty submission | judge exit **1**, reward **0**, 11/12 judge tests fail (the seed-preservation baseline passes) | `docs/evidence/empty-run.txt`, `docs/evidence/empty-run-summary.json` |
| Mutation testing | **24/24** non-equivalent mutants killed (22 by the judge, 2 by reference-behaviour tests) | `docs/ac3-mutation.jsonl`, `docs/mutation-report.md` |
| Independent model trial | trial reward **1** (12/12), replay reward **1**, anti-cheat audit **PASS**; 18.3 minutes, token usage unavailable | `trial/`, `docs/ac5-audit.txt` |
| Milestones | M0–M5 with dependency graph, checkpoints and timeline; `check_trace.py` passes | `milestones/`, `docs/evidence/check-trace.txt` |
| Provenance | MIT (code) + CC0-1.0 (synthetic data/docs), SOURCES.csv, third-party licences | `LICENSE`, `SOURCES.csv`, `licenses/THIRD_PARTY.md` |

## Repository layout

```
instruction.md              task statement + acceptance contract R1-R12
task.toml                   Harbor metadata (timeouts, resources, difficulty)
environment/                Dockerfile, docker-compose.yaml, entrypoint.sh, requirements.txt
environment/app/finmid/     schema.sql, seed.py, reopen.py, control_plane.py, config.py, db.py
solution/                   solve.sh + finmid_recover.py  (oracle; NOT in the agent image)
tests/                      judge suite (12 tests), test.sh, conftest.py, golden.json
tests_reference/            reference-behaviour tests (idempotency, concurrency, locks, API)
tools/                      harbor_local.py, run_mutations.py, build_manifest.py, render_dependency.py
scripts/audit_anticheat.py  AC5 anti-cheat audit
check_trace.py              AC4 milestone trace validator
milestones/                 milestones.md, dependency.mmd/.svg, checkpoints.json, timeline.jsonl
trial/                      independent model trial: transcript, repair/, report, TRIAL.md
docs/                       DESIGN.md, evidence/, mutation-report.md, ac3-mutation.jsonl, ac5-audit.txt
docs/manifest.json          sha256 of task definition used by the anti-cheat audit
licenses/, SOURCES.csv, LICENSE
```

## Quickstart

Prerequisites: Docker with the compose plugin (images `postgres:16-alpine`,
`redis:7.2-alpine`, `python:3.11-slim`). Build and start the task environment:

```bash
cd environment
docker compose -p finmid17006 up -d --build
docker compose -p finmid17006 exec main python -c "import finmid, psycopg, redis; print('env ok')"
```

The entrypoint waits for PostgreSQL, seeds the synthetic ledger once if it is empty, starts
the FastAPI control plane inside the container and keeps the container alive. Environment
variables inside `main`: `FINMID_PG_DSN`, `FINMID_REDIS_URL`, `FINMID_REPORT_PATH`,
`FINMID_ACTOR`, `FINMID_LEASE_TTL_SECONDS`. The compose credentials (`finmid` /
`finmid_local_dev`) are synthetic development values, not real credentials.

Emulated Harbor lifecycle on the host (Harbor CLI is not required): set `FINMID_PG_DSN`,
`FINMID_REDIS_URL`, `FINMID_PG_ADMIN_DSN` to the compose-published endpoints of your run, then:

```bash
python tools/harbor_local.py run --mode oracle --label oracle-run
python tools/harbor_local.py run --mode empty  --label empty-run
```

`--mode oracle` resets+seeds the database, runs `solution/finmid_recover.py`, then the judge
suite and writes `reward.txt`, `junit.xml` and an evidence log. `--mode empty` skips the
solution. In a containerised run, copy `solution/` to `/solution` and `tests/` to `/tests`,
run `bash /solution/solve.sh`, then `bash /tests/test.sh` (reward directory `/logs/verifier`).

Other verification commands:

```bash
python tools/run_mutations.py            # AC3: 24 mutants x fresh seed x judge
python scripts/audit_anticheat.py --script trial/repair/repair.py   # AC5 audit + replay
python check_trace.py                    # AC4 milestone trace
python tools/build_manifest.py --check   # definition unchanged
```

## How grading works

`tests/test_recovery.py` (12 tests) checks instruction.md R1–R12 from the outside:
survival of the 31,000 seed vouchers/lines, approved reopen/reclose of 36 periods, audit
rows, one-for-one reversal of the 12,600 duplicates, reversal + effective-rate correction of
the 326 FX-affected originals, an independent signed-net oracle recomputed from
`source_document` × effective `fx_rate`, materialised balances and trial balance, contiguous
voucher numbering and sequence, a valid/enforcing unique index, stale-lock cleanup in
PostgreSQL and Redis, a single completed `recovery_run` plus the JSON report, and the Redis
`recovery.completed` stream event. `tests/test.sh` writes reward 1 only if all 12 pass.
The judge never imports the reference solution.

`tests_reference/` adds operational tests for the reference implementation: second-run
no-op, two concurrent runs (one winner, one exit 3, no double posting), active-lock refusal
(exit 3, no changes), invalid/inactive/non-controller approver rejection (exit 2), lease
release + event, and the FastAPI reopen/reclose approval gate.

## Provenance, licensing, AI use

Everything was written for this task. The synthetic dataset is generated by
`environment/app/finmid/seed.py` with random seed 17006; it contains no real production
data, personal data, valid credentials or third-party proprietary content. Code is MIT;
synthetic data and documentation are CC0-1.0 (AI training/evaluation and modification
explicitly permitted). Component licences are listed in `SOURCES.csv` and
`licenses/THIRD_PARTY.md`.

## Notes and boundaries

- The build machine had no Harbor CLI; the task follows the Harbor layout and compose
  topology, and the lifecycle is verified by the local emulation runner, the container-level
  smoke run (see `docs/evidence/`) and the recorded oracle/empty/mutation/trial runs.
- The judge asserts the contract rather than an implementation: any repair that leaves the
  end state of R1–R12 passes. Reversal lines must use swapped debit/credit directions with
  positive amounts (the contract fixes this representation). Monetary rounding is half-up
  to two decimals at line level; FX effective-rate selection is the highest version whose
  range covers `period_end`.
- `docs/evidence/*.txt` are raw local run logs; host addresses were normalised to compose
  service names and the working directory to `/app` before publication, without changing any
  result, exit code or count.