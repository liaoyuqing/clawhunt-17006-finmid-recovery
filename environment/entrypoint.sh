#!/bin/sh
# Wait for PostgreSQL, seed once if the database is empty, then keep the
# control plane running and the container alive for the agent.
set -eu

python - <<'PY'
import os, time
import psycopg
dsn = os.environ["FINMID_PG_DSN"]
last = None
for _ in range(90):
    try:
        with psycopg.connect(dsn, connect_timeout=3) as conn:
            conn.execute("SELECT 1")
        break
    except Exception as exc:
        last = exc
        time.sleep(1)
else:
    raise SystemExit(f"postgres is not reachable: {last}")
PY

if [ "${FINMID_AUTOSEED:-1}" = "1" ]; then
python - <<'PY'
import os
import psycopg
from finmid.seed import seed
dsn = os.environ["FINMID_PG_DSN"]
with psycopg.connect(dsn, connect_timeout=5) as conn:
    exists = conn.execute("SELECT to_regclass('public.period') IS NOT NULL").fetchone()[0]
if not exists:
    seed(dsn=dsn, redis_url=os.environ.get("FINMID_REDIS_URL"), reset=True)
    print("finmid: seeded synthetic ledger", flush=True)
PY
fi

python -m finmid.control_plane >/tmp/control_plane.log 2>&1 &
exec sleep infinity
