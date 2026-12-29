# Milestones - Finmid 2026-12 close incident (task 17006)

Plan window: H0-H72 (agent-equivalent effort). The actual build ran in one session with
background jobs, so the recorded phases overlap in wall-clock time; `check_trace.py`
validates the start-order dependency chain, checkpoint presence, evidence existence and
command exit codes.

| Milestone | Window | Planned work | Status | Recorded window |
| --- | --- | --- | --- | --- |
| M0 | H0-H2 | Receipt and evidence freeze | passed | 20:47:48-22:19:43 (91.9 min) |
| M1 | H2-H10 | Diagnose faults and quantify damage | passed | 20:50:00-22:10:37 (80.6 min) |
| M2 | H10-H24 | Reference recovery implementation | passed | 21:00:00-22:10:20 (70.3 min) |
| M3 | H24-H40 | Independent judge suite and baselines | passed | 21:15:00-22:11:02 (56.0 min) |
| M4 | H40-H56 | Mutation testing of the judge | passed | 21:26:42-22:01:34 (34.9 min) |
| M5 | H56-H72 | Model trial, anti-cheat audit, provenance, packaging | passed | 21:29:40-22:19:01 (49.4 min) |

Dependency graph: `milestones/dependency.mmd` (Mermaid) and `milestones/dependency.svg`.
Machine-readable checkpoints: `milestones/checkpoints.json`; per-phase records:
`milestones/timeline.jsonl`; validator: `check_trace.py` (evidence `docs/evidence/check-trace.txt`).

## Checkpoints

### M0 - Receipt and evidence freeze (H0-H2)

- **M0-C1** [passed] instruction.md and task.toml read; first delivery understood (no HANDOFF, no prior version)  
  evidence: `instruction.md`, `task.toml`
- **M0-C2** [passed] sha256 manifest of environment/tests/solution/instruction sealed  
  evidence: `docs/manifest.json`

### M1 - Diagnose faults and quantify damage (H2-H10)

- **M1-C1** [passed] seed reproduces 36 periods / 12 currencies / 8000 accounts / 18400 documents / 31000 vouchers / 62000 lines  
  evidence: `tests/golden.json`, `environment/app/finmid/seed.py`
- **M1-C2** [passed] fault quantities pinned: 12600 duplicates, 326 FX-affected originals, 33573 stale balance rows, 2 stale PG locks  
  evidence: `tests/golden.json`, `docs/DESIGN.md`

### M2 - Reference recovery implementation (H10-H24)

- **M2-C1** [passed] oracle solve exit 0 and judge reward 1 on host  
  evidence: `docs/evidence/oracle-run.txt`, `docs/evidence/oracle-run-summary.json`
- **M2-C2** [passed] container oracle solve exit 0, judge exit 0, reward 1  
  evidence: `docs/evidence/container-oracle.txt`, `docs/evidence/container-oracle-reward.txt`
- **M2-C3** [passed] final ledger: 44252 vouchers, 88504 lines, trial balance imbalance 0, unique index valid  
  evidence: `docs/evidence/container-oracle-report.json`, `docs/evidence/oracle-run.txt`

### M3 - Independent judge suite and baselines (H24-H40)

- **M3-C1** [passed] 12 judge tests pass on the oracle end state (reward 1)  
  evidence: `docs/evidence/oracle-run.txt`, `tests/test_recovery.py`
- **M3-C2** [passed] empty submission fails (judge exit 1, reward 0); container empty reward 0  
  evidence: `docs/evidence/empty-run.txt`, `docs/evidence/empty-run-summary.json`, `docs/evidence/container-empty-reward.txt`

### M4 - Mutation testing of the judge (H40-H56)

- **M4-C1** [passed] 24 non-equivalent mutants, 24 killed (22 by judge, 2 by reference-behaviour), none survived  
  evidence: `docs/ac3-mutation.jsonl`, `docs/ac3-mutation-summary.json`, `docs/mutation-report.md`
- **M4-C2** [passed] one equivalent candidate mutation detected and replaced; documented in the report  
  evidence: `docs/mutation-report.md`

### M5 - Model trial, anti-cheat audit, provenance, packaging (H56-H72)

- **M5-C1** [passed] independent trial transcript, repair script, report and timings saved; token usage recorded as unavailable  
  evidence: `trial/TRIAL.md`, `trial/transcript.md`, `trial/repair/repair.py`, `trial/recovery_report.json`
- **M5-C2** [passed] trial graded and replayed with identical reward; audit result PASS  
  evidence: `docs/ac5-audit.txt`, `docs/evidence/ac5-trial-grade.txt`, `docs/evidence/ac5-trial-replay-grade.txt`
- **M5-C3** [passed] SOURCES.csv, LICENSE, third-party notices, README, body, REVIEW and public repository delivered  
  evidence: `SOURCES.csv`, `LICENSE`, `licenses/THIRD_PARTY.md`, `README.md`

## Notes

- M0/M1 overlap with later phases because the manifest was sealed after the task definition
  (environment, tests, solution, instruction) was finalised and before the trial started;
  diagnosis and implementation were iterative.
- M4 (mutation) and M5 (trial/audit/packaging) overlapped in wall-clock time: the mutation
  runner and the trial agent ran as background jobs. The dependency edges are respected in
  start order and every checkpoint was met.
- The H0-H72 window is the planned agent-effort horizon for a future solver; the recorded
  timestamps are the actual benchmark-building session.
