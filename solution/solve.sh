#!/usr/bin/env bash
# Oracle reference solution entry point (run inside the task main container).
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export FINMID_ACTOR="${FINMID_ACTOR:-recovery-agent}"
export FINMID_REPORT_PATH="${FINMID_REPORT_PATH:-/app/output/recovery_report.json}"
mkdir -p "$(dirname "$FINMID_REPORT_PATH")"
python "$SCRIPT_DIR/finmid_recover.py" --approver "${FINMID_APPROVER:-A001}" --actor "$FINMID_ACTOR"
