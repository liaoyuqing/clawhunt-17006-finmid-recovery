#!/usr/bin/env sh
# Finmid 2026-12 close-incident recovery entry point (POSIX shell).
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
TASK_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)
export PYTHONPATH="${PYTHONPATH:-$TASK_ROOT/environment/app}"
export FINMID_PG_DSN="${FINMID_PG_DSN:-postgresql://finmid:finmid_local_dev@postgres:5432/finmid_trial}"
export FINMID_REDIS_URL="${FINMID_REDIS_URL:-redis://redis:6379/5}"
export FINMID_REPORT_PATH="${FINMID_REPORT_PATH:-$TASK_ROOT/trial/recovery_report.json}"
export FINMID_ACTOR="${FINMID_ACTOR:-recovery-agent}"
export FINMID_LEASE_TTL_SECONDS="${FINMID_LEASE_TTL_SECONDS:-900}"
export PYTHONUTF8="${PYTHONUTF8:-1}"
exec python "$SCRIPT_DIR/repair.py"
