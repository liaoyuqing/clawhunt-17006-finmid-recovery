from finmid import db
conn = db.connect(autocommit=True)
def q(sql, params=None):
    return conn.execute(sql, params).fetchall()
print('fx mismatch orig by period:', q('''
  select v.period_code, count(*), min(v.voucher_no), max(v.voucher_no)
  from voucher v join period p on p.period_code=v.period_code
  join fx_rate f on f.currency_code=v.currency_code and p.period_end between f.effective_from and f.effective_to
  where v.voucher_no<=18400 and v.rate<>f.rate group by 1 order by 1'''))
print('fx mismatch orig total:', q('''
  select count(*) from voucher v join period p on p.period_code=v.period_code
  join fx_rate f on f.currency_code=v.currency_code and p.period_end between f.effective_from and f.effective_to
  where v.voucher_no<=18400 and v.rate<>f.rate'''))
print('orig rate versions:', q('''select v.rate=(select rate from fx_rate f where f.currency_code=v.currency_code and f.version=1 and f.effective_from<=p.period_end and f.effective_to>=p.period_end) ok, count(*) from voucher v join period p on p.period_code=v.period_code where v.voucher_no<=18400 group by 1'''))
print('dup by period:', q('select period_code, count(*) from voucher where voucher_no>18400 group by 1 order by 1 limit 40'))
print('dup rate check vs v2:', q('''select count(*) from voucher v where v.voucher_no>18400 and v.rate = (select rate from fx_rate f where f.currency_code=v.currency_code and f.version=2)'''))
print('dup total by batch:', q("select batch_id, count(*) from voucher where voucher_no>18400 group by 1"))
print('period dup counts summary:', q('select min(c), max(c), count(*) from (select period_code, count(*) c from voucher where voucher_no>18400 group by 1) x'))
print('orig by period:', q('select min(c), max(c), count(*) from (select period_code, count(*) c from voucher where voucher_no<=18400 group by 1) x'))
print('journal per voucher !=2:', q('select count(*) from (select voucher_id, count(*) c from journal_line group by 1 having c<>2) x'))
print('dup journal mirror check:', q('''select count(*) from voucher d join voucher o on o.source_doc_id=d.source_doc_id and o.source_line=d.source_line and o.voucher_no<=18400 where d.voucher_no>18400 and d.amount_orig<>o.amount_orig'''))
print('simple docs duped 1:', q('select count(*) from voucher v where v.voucher_no>18400 and exists (select 1 from voucher x where x.voucher_no between 1 and 18400 and x.source_doc_id=v.source_doc_id and x.source_line=v.source_line)'))
print('orig voucher amount_base mismatch:', q('select count(*) from voucher where voucher_no<=18400 and amount_base <> round(amount_orig*rate,2)'))
print('dup amount_base mismatch:', q('select count(*) from voucher where voucher_no>18400 and amount_base <> round(amount_orig*rate,2)'))
print('dec orig count:', q("select count(*), min(voucher_no), max(voucher_no) from voucher where period_code='2026-12' and voucher_no<=18400"))
print('dec dup count:', q("select count(*), min(voucher_no), max(voucher_no) from voucher where period_code='2026-12' and voucher_no>18400"))
print('dec orig rates:', q("select rate, count(*) from voucher where period_code='2026-12' and voucher_no<=18400 group by 1"))
print('dec eff rates:', q("select f.rate, count(*) from fx_rate f join period p on p.period_code='2026-12' where p.period_end between f.effective_from and f.effective_to group by 1"))
print('dec sample:', q("select currency_code, count(*) from voucher where period_code='2026-12' and voucher_no<=18400 group by 1"))
print('balance rows per period:', q('select count(*) from account_balance group by period_code order by 1 limit 5'))
print('max account_balance period:', q('select max(period_code), min(period_code) from account_balance'))
print('trial balance rows:', q('select count(*) from v_trial_balance'))
print('period closed_at:', q('select period_code, status, close_version, closed_at, reopened_at from period order by period_code'))
print('voucher_id max:', q('select max(voucher_id), min(voucher_id) from voucher'))
print('journal line id max:', q('select max(line_id), min(line_id) from journal_line'))
conn.close()
