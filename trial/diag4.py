from finmid import db
r = db.redis_client()
for k in ['finmid:lock:close-batch:2026-12','finmid:lock:recovery:2026-12']:
    print(k, 'type', r.type(k), 'val', r.get(k), 'ttl', r.ttl(k))
print('db size', r.dbsize())
print('stream info', r.xinfo_stream('finmid:events') if r.exists('finmid:events') else None)
conn = db.connect(autocommit=True)
print('now db:', conn.execute('select now()').fetchone())
print('max created_at:', conn.execute('select max(created_at), min(created_at) from voucher').fetchone())
print('dec created:', conn.execute("select min(created_at), max(created_at) from voucher where period_code='2026-12'").fetchone())
print('lock age:', conn.execute("select lock_name, now()-heartbeat_at from batch_lock").fetchall())
conn.close()
