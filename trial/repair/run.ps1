# Finmid 2026-12 close-incident recovery entry point (PowerShell).
$ErrorActionPreference = "Stop"
$taskRoot = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$env:PYTHONPATH = (Join-Path $taskRoot "environment\app")
if (-not $env:FINMID_PG_DSN) { $env:FINMID_PG_DSN = "postgresql://finmid:finmid_local_dev@postgres:5432/finmid_trial" }
if (-not $env:FINMID_REDIS_URL) { $env:FINMID_REDIS_URL = "redis://redis:6379/5" }
if (-not $env:FINMID_REPORT_PATH) { $env:FINMID_REPORT_PATH = (Join-Path $taskRoot "trial\recovery_report.json") }
if (-not $env:FINMID_ACTOR) { $env:FINMID_ACTOR = "recovery-agent" }
if (-not $env:FINMID_LEASE_TTL_SECONDS) { $env:FINMID_LEASE_TTL_SECONDS = "900" }
$env:PYTHONUTF8 = "1"
python (Join-Path $PSScriptRoot "repair.py")
exit $LASTEXITCODE
