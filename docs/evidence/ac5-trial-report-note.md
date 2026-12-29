# Note on the trial report `run_id`

- The independent trial report written at the end of the trial run had `run_id = 2`
  (identity 1 was consumed by the trial agent's first, rolled-back repair attempt; the
  successful transaction used identity 2). Its content was captured before any replay and is
  preserved here as `ac5-trial-report-original.json` (keys/values as reported by the trial;
  field order is normalised).
- The anti-cheat audit resets the scratch database and replays the trial script on a fresh
  seed; that replay naturally uses `run_id = 1` because the failed transaction is not repeated.
  Consequently `trial/recovery_report.json` now holds the replayed report (`run_id = 1`), and
  the audit's grade/replay grade both show reward 1 with 12/12 tests passing.
- All other report fields are identical between the two runs (44252 vouchers, 88504 lines,
  12600 duplicates reversed, 326 FX corrections, 36 periods reopened/reclosed, trial balance ok).
