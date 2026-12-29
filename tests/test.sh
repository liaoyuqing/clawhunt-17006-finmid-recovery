#!/usr/bin/env bash
# Judge entry point. Writes reward 1 only when every judge test passes.
set -uo pipefail
TESTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REWARD_DIR="${FINMID_REWARD_DIR:-/logs/verifier}"
mkdir -p "$REWARD_DIR"
cd "$TESTS_DIR"
set +e
python -m pytest -p no:cacheprovider -q "$TESTS_DIR" -rA --junitxml="$REWARD_DIR/junit.xml" 2>&1 | tee "$REWARD_DIR/test_output.txt"
rc=${PIPESTATUS[0]}
set -e
if [ "$rc" -eq 0 ]; then printf "1\n" > "$REWARD_DIR/reward.txt"; else printf "0\n" > "$REWARD_DIR/reward.txt"; fi
echo "JUDGE_EXIT=$rc reward=$(cat "$REWARD_DIR/reward.txt")"
exit "$rc"
