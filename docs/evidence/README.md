# Evidence index

Raw verification logs produced while building and validating task 17006.

| File | What it proves |
| --- | --- |
| `oracle-run.txt` / `oracle-run-summary.json` | host emulation: seed -> reference solution -> judge. seed_exit 0, solve_exit 0, judge_exit 0, reward 1, 12 passed / 0 failed. |
| `empty-run.txt` / `empty-run-summary.json` | host emulation: seed -> judge only. judge_exit 1, reward 0, 1 passed (seed-preservation baseline) / 11 failed. |
| `container-oracle.txt`, `container-oracle-reward.txt`, `container-oracle-report.json`, `container-oracle-test-output.txt` | compose container `main` + `postgres` + `redis`: reset+seed, `/oracle/solve.sh` replayed inside the built image, `/grader/test.sh` gave reward 1 (12 passed) with the updated judge test. |
| `container-empty.txt`, `container-empty-reward.txt`, `container-empty-test-output.txt` | same container, reset+seed without the solution: test.sh reward 0 (judge exit 1). |
| `mutation-run.txt` | combined raw logs of the 24-mutant runs (main stream, parallel R stream, fixed M10b re-run). |
| `check-trace.txt` | `python check_trace.py` output: MILESTONE_TRACE_OK. |
| `ac5-trial-grade.txt`, `ac5-trial-state.json`, `ac5-trial-report-original.json` | judge grading and state snapshot of the database produced by the independent model trial; replay script output in `ac5-trial-replay.txt`; replay grading in `ac5-trial-replay-grade.txt`. |
| `delivery-lint.txt` | local hygiene scan of the delivery body and assets (exit 0, 7,820 characters, 9 assets, no risk items). |
| `solution-draft.txt` | platform draft self-check (HTTP 200, draft version 1; no precheck quota used). |
| `anon-check.txt` | anonymous access checks against the public repository at the recorded snapshots (repo page, API and sampled raw files all HTTP 200; earlier snapshots record 85 and 88 blobs with short commit ids). |

Normalisation for publication: `docs/evidence/*` and `trial/*` are raw run outputs, but host
loopback endpoints were rewritten to the compose service names (`postgres:5432` /
`redis:6379`), the host working directory to `/app`, and the host Python executable to
`python` in a one-off maintenance pass before publication (the pass script itself is not
shipped). Exit codes, counts, rewards, SQL and timings are unchanged. The trial replay
grading in `docs/ac5-audit.txt` was executed before this normalisation. Host-specific DSNs
and the synthetic compose development credential (`finmid` / `finmid_local_dev`) are
development-only values defined in `environment/docker-compose.yaml`; no platform or real
middleware credential appears in any file or log.