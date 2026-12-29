from finmid import db
conn = db.connect()
conn.execute('CREATE INDEX IF NOT EXISTS _tmp_recovery_check_reversal ON voucher (reversal_of)')
conn.execute('CREATE INDEX IF NOT EXISTS _tmp_recovery_check_replaces ON voucher (replaces_voucher_id)')
print('created', conn.execute("select indexname from pg_indexes where indexname like '_tmp_recovery%'").fetchall())
conn.rollback()
print('after rollback', conn.execute("select indexname from pg_indexes where indexname like '_tmp_recovery%'").fetchall())
conn.close()
