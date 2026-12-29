import sys
from datetime import datetime, timezone
from finmid import db
mode = sys.argv[1]
conn = db.connect(autocommit=True)
r = db.redis_client()
if mode == 'set-db':
    conn.execute("INSERT INTO batch_lock (lock_name, holder, acquired_at, heartbeat_at) VALUES ('close-batch:2026-12','active-worker-test', now(), now()) ON CONFLICT (lock_name) DO UPDATE SET heartbeat_at=now(), holder='active-worker-test'")
    print('active db lock set')
elif mode == 'del-db':
    conn.execute("DELETE FROM batch_lock WHERE lock_name='close-batch:2026-12' AND holder='active-worker-test'")
    print('active db lock removed')
elif mode == 'set-redis':
    import json
    r.set('finmid:lock:close-batch:2026-12', json.dumps({'holder':'active-worker-test','heartbeat_at':datetime.now(timezone.utc).isoformat()}), ex=900)
    print('active redis lock set')
elif mode == 'del-redis':
    r.delete('finmid:lock:close-batch:2026-12')
    print('active redis lock removed')
elif mode == 'counts':
    print('vouchers', conn.execute('select count(*) from voucher').fetchone()[0], 'lines', conn.execute('select count(*) from journal_line').fetchone()[0], 'locks', conn.execute('select count(*) from batch_lock').fetchone()[0], 'redis keys', r.keys('finmid:lock:*'))
conn.close()
