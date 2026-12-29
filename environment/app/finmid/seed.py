"""Deterministic synthetic dataset for the Finmid 2026-12 close incident.

Everything here is synthetic: period, currency, account, document and rate
values are generated from a fixed seed and contain no real accounting data.
"""
from __future__ import annotations

import argparse
import calendar
import io
import json
import math
import os
import random
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

import psycopg
import redis as redis_lib

from . import config

SEED = 17006
N_PERIODS = 36
N_ACCOUNTS = 8000
N_CURRENCIES = 12
N_DOCS = 18400
N_DUPLICATES = 12600
DUP_FIRST_VOUCHER_NO = N_DOCS + 1
DUP_LAST_VOUCHER_NO = N_DOCS + N_DUPLICATES
BATCH_WINDOW = datetime(2026, 12, 28, 2, 10, tzinfo=timezone.utc)
RERUN_WINDOW = datetime(2026, 12, 28, 3, 0, tzinfo=timezone.utc)
V2_EFFECTIVE_FROM = date(2027, 1, 1)
V2_EFFECTIVE_TO = date(2027, 12, 31)
STALE_LOCKS = (
    ("close-batch:2026-12", "close-worker-3", datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc),
     datetime(2026, 12, 28, 2, 55, tzinfo=timezone.utc)),
    ("recovery:2026-12", "recovery-worker-1", datetime(2026, 12, 27, 23, 30, tzinfo=timezone.utc),
     datetime(2026, 12, 27, 23, 40, tzinfo=timezone.utc)),
)
CURRENCIES = [
    ("CNY", "人民币", 2, "1"),
    ("USD", "美元", 2, "7.1023"),
    ("EUR", "欧元", 2, "7.7315"),
    ("JPY", "日元", 0, "0.0471"),
    ("GBP", "英镑", 2, "9.0126"),
    ("HKD", "港币", 2, "0.9112"),
    ("SGD", "新加坡元", 2, "5.3284"),
    ("AUD", "澳大利亚元", 2, "4.6755"),
    ("CAD", "加拿大元", 2, "5.2148"),
    ("CHF", "瑞士法郎", 2, "7.8803"),
    ("KRW", "韩元", 0, "0.00524"),
    ("INR", "印度卢比", 2, "0.0842"),
]
CURRENCY_WEIGHTS = {"CNY": 0.35, "USD": 0.20, "EUR": 0.12}
DEFAULT_CURRENCY_WEIGHT = (1.0 - 0.35 - 0.20 - 0.12) / 9.0
ACCOUNT_TYPES = ["asset"] * 3000 + ["liability"] * 1800 + ["equity"] * 1000 + \
                ["revenue"] * 1200 + ["expense"] * 1000
APPROVERS = [
    ("A001", "审阅人甲", "period_controller", True),
    ("A002", "审阅人乙", "period_controller", False),
    ("A003", "审阅人丙", "finance_manager", True),
    ("A004", "审阅人丁", "period_controller", True),
]
BASE_RATES = {c[0]: Decimal(c[3]) for c in CURRENCIES}


def round2(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def round8(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.00000001"), rounding=ROUND_HALF_UP)


def build_periods() -> list[tuple]:
    periods = []
    for idx in range(N_PERIODS):
        y, m = 2024 + idx // 12, idx % 12 + 1
        start = date(y, m, 1)
        end = date(y, m, calendar.monthrange(y, m)[1])
        periods.append((f"{y:04d}-{m:02d}", start, end))
    return periods


def build_rates(periods: list[tuple]) -> dict:
    """v1: per-period published closing rate; v2: next-year rate published early."""
    rates = {}
    for idx, (code, start, end) in enumerate(periods):
        for cidx, c in enumerate(CURRENCIES):
            code_cur = c[0]
            if code_cur == "CNY":
                rate = Decimal("1.00000000")
            else:
                drift = Decimal(str(round(0.015 * math.sin(idx * 0.61 + cidx * 1.13), 6)))
                rate = round8(BASE_RATES[code_cur] * (Decimal("1") + drift))
            rates[(code, code_cur, 1)] = rate
    last_code = periods[-1][0]
    for cidx, c in enumerate(CURRENCIES):
        code_cur = c[0]
        if code_cur == "CNY":
            v2 = Decimal("1.00000000")
        else:
            v2 = round8(rates[(last_code, code_cur, 1)] * Decimal("1.031")
                        + Decimal(cidx) * Decimal("0.0005"))
        rates[("v2", code_cur, 2)] = v2
    return rates


def copy_rows(cur, table: str, columns: list[str], rows: list[tuple]) -> None:
    buf = io.StringIO()
    for row in rows:
        cells = []
        for value in row:
            if value is None:
                cells.append("\\N")
            else:
                text = str(value)
                cells.append(text.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n"))
        buf.write("\t".join(cells) + "\n")
    buf.seek(0)
    with cur.copy(f"COPY {table} ({chr(44).join(columns)}) FROM STDIN") as copy:
        copy.write(buf.read())


def build_dataset():
    rng = random.Random(SEED)
    periods = build_periods()
    rates = build_rates(periods)
    period_codes = [p[0] for p in periods]
    last_period = period_codes[-1]
    period_meta = {p[0]: (p[1], p[2]) for p in periods}

    cur_names = [c[0] for c in CURRENCIES]
    weights = [CURRENCY_WEIGHTS.get(c, DEFAULT_CURRENCY_WEIGHT) for c in cur_names]

    docs = []
    docs_by_period = defaultdict(list)
    doc_rows = []
    for pid_idx, pc in enumerate(period_codes):
        for _ in range(511 + (1 if pid_idx < 4 else 0)):
            doc_id = len(docs) + 1
            cur = rng.choices(cur_names, weights=weights, k=1)[0]
            if cur in ("JPY", "KRW"):
                amount = Decimal(rng.randint(1000, 9_000_000))
            else:
                amount = Decimal(rng.randint(10_000, 90_000_000)) / Decimal("100")
            dr = rng.randint(1, N_ACCOUNTS)
            cr = rng.randint(1, N_ACCOUNTS)
            while cr == dr:
                cr = rng.randint(1, N_ACCOUNTS)
            start, end = period_meta[pc]
            doc_date = start + timedelta(days=rng.randrange(0, 28))
            doc = {"doc_id": doc_id, "period_code": pc, "currency_code": cur,
                   "amount_orig": amount, "debit_account_id": dr, "credit_account_id": cr,
                   "doc_date": doc_date}
            docs.append(doc)
            docs_by_period[pc].append(doc)
            doc_rows.append((doc_id, f"SD{doc_id:06d}", pc, cur, doc_date, amount, dr, cr,
                             f"合成业务凭证 {doc_id:06d}"))
    assert len(docs) == N_DOCS, len(docs)

    voucher_rows = []
    line_rows = []
    fx_affected = 0
    for doc in docs:
        pc = doc["period_code"]
        cur = doc["currency_code"]
        if pc == last_period:
            rate = rates[("v2", cur, 2)]
            created = BATCH_WINDOW.replace(minute=10)
        else:
            rate = rates[(pc, cur, 1)]
            created = datetime.combine(period_meta[pc][1] + timedelta(days=2), time(2, 0), tzinfo=timezone.utc)
        base = round2(doc["amount_orig"] * rate)
        effective = rates[(pc, cur, 1)]
        if rate != effective:
            fx_affected += 1
        vid = doc["doc_id"]
        voucher_rows.append((vid, vid, pc, doc["doc_id"], 1, cur, doc["amount_orig"], rate, base,
                             f"close-batch:{pc}", "posted", created))
        line_rows.append((vid, doc["debit_account_id"], "D", base))
        line_rows.append((vid, doc["credit_account_id"], "C", base))

    dup_vouchers = []
    for i in range(N_DUPLICATES):
        pc = period_codes[i % N_PERIODS]
        docs_in_period = docs_by_period[pc]
        doc = docs_in_period[(i // N_PERIODS) % len(docs_in_period)]
        cur = doc["currency_code"]
        rate = rates[("v2", cur, 2)]
        base = round2(doc["amount_orig"] * rate)
        vno = DUP_FIRST_VOUCHER_NO + i
        created = RERUN_WINDOW + timedelta(seconds=i)
        voucher_rows.append((vno, vno, pc, doc["doc_id"], 1, cur, doc["amount_orig"], rate, base,
                             "close-batch-rerun:2026-12", "posted", created))
        line_rows.append((vno, doc["debit_account_id"], "D", base))
        line_rows.append((vno, doc["credit_account_id"], "C", base))
        dup_vouchers.append(vno)

    # account_balance holds the snapshot produced by the 2026-11 close: it only
    # covers periods up to 2026-11 and predates the failed December batch.
    debit = defaultdict(Decimal)
    credit = defaultdict(Decimal)
    period_totals = defaultdict(Decimal)
    for doc in docs:
        pc = doc["period_code"]
        if pc == last_period:
            continue
        cur = doc["currency_code"]
        base = round2(doc["amount_orig"] * rates[(pc, cur, 1)])
        debit[(pc, doc["debit_account_id"])] += base
        credit[(pc, doc["credit_account_id"])] += base
    for doc in docs:
        pc = doc["period_code"]
        base = round2(doc["amount_orig"] * rates[(pc, doc["currency_code"], 1)])
        period_totals[pc] += base
    period_nets = defaultdict(lambda: defaultdict(Decimal))
    for doc in docs:
        pc = doc["period_code"]
        base = round2(doc["amount_orig"] * rates[(pc, doc["currency_code"], 1)])
        period_nets[pc][doc["debit_account_id"]] += base
        period_nets[pc][doc["credit_account_id"]] -= base
    net_debit_totals = {pc: sum((v for v in accts.values() if v > 0), Decimal("0.00"))
                        for pc, accts in period_nets.items()}
    balance_rows = []
    for key in sorted(set(debit) | set(credit)):
        d = debit.get(key, Decimal("0.00"))
        c = credit.get(key, Decimal("0.00"))
        balance_rows.append((key[0], key[1], d, c, d - c))

    account_rows = []
    for aid in range(1, N_ACCOUNTS + 1):
        account_rows.append((aid, f"ACCT-{aid:05d}", f"合成科目{aid:05d}", ACCOUNT_TYPES[aid - 1], True))
    period_rows = []
    for pc, start, end in periods:
        if pc == last_period:
            closed_at = datetime(2026, 12, 28, 4, 5, tzinfo=timezone.utc)
        else:
            closed_at = datetime.combine(end + timedelta(days=2), time(6, 0), tzinfo=timezone.utc)
        period_rows.append((pc, start, end, "closed", 1, closed_at, None))
    fx_rows = []
    for idx, (pc, start, end) in enumerate(periods):
        for c in CURRENCIES:
            fx_rows.append((c[0], 1, start, end, rates[(pc, c[0], 1)], "synthetic-close-rate"))
    for c in CURRENCIES:
        fx_rows.append((c[0], 2, V2_EFFECTIVE_FROM, V2_EFFECTIVE_TO, rates[("v2", c[0], 2)],
                        "synthetic-next-year-rate-preloaded"))

    audit_rows = [
        (datetime(2026, 11, 3, 1, 0, tzinfo=timezone.utc), "close-worker-3", "batch_started",
         "2026-11", "batch", {"batch_id": "close-batch:2026-11"}),
        (datetime(2026, 11, 3, 1, 25, tzinfo=timezone.utc), "close-worker-3", "batch_completed",
         "2026-11", "batch", {"batch_id": "close-batch:2026-11", "posted": 511}),
        (datetime(2026, 12, 28, 2, 0, tzinfo=timezone.utc), "close-worker-3", "batch_started",
         "2026-12", "batch", {"batch_id": "close-batch:2026-12"}),
        (datetime(2026, 12, 28, 2, 40, tzinfo=timezone.utc), "close-worker-3", "batch_failed",
         "2026-12", "batch", {"error": "lease_lost_during_commit", "attempt": 1}),
        (datetime(2026, 12, 28, 2, 50, tzinfo=timezone.utc), "close-worker-3", "batch_retry",
         "2026-12", "batch", {"attempt": 2, "mode": "replay_all_periods"}),
        (datetime(2026, 12, 28, 3, 5, tzinfo=timezone.utc), "close-worker-3", "batch_failed",
         "2026-12", "batch", {"error": "lock_timeout", "attempt": 2}),
        (datetime(2026, 12, 28, 3, 10, tzinfo=timezone.utc), "close-worker-3", "batch_retry",
         "2026-12", "batch", {"attempt": 3, "mode": "replay_all_periods"}),
        (datetime(2026, 12, 28, 3, 30, tzinfo=timezone.utc), "close-worker-3", "batch_failed",
         "2026-12", "batch", {"error": "lease_lost_during_commit", "attempt": 3}),
        (datetime(2026, 12, 28, 4, 5, tzinfo=timezone.utc), "close-operator", "period_closed_forced",
         "2026-12", "period", {"forced": True, "reason": "operator accepted batch as complete"}),
    ]

    summary = {
        "seed": SEED,
        "periods": N_PERIODS,
        "currencies": N_CURRENCIES,
        "accounts": N_ACCOUNTS,
        "approvers": len(APPROVERS),
        "source_documents": len(docs),
        "original_vouchers": N_DOCS,
        "duplicate_vouchers": N_DUPLICATES,
        "seed_vouchers": len(voucher_rows),
        "seed_journal_lines": len(line_rows),
        "fx_affected_originals": fx_affected,
        "expected_reversals": N_DUPLICATES + fx_affected,
        "expected_corrections": fx_affected,
        "expected_final_vouchers": len(voucher_rows) + (N_DUPLICATES + fx_affected) + fx_affected,
        "expected_reopen_periods": N_PERIODS,
        "balance_rows_seeded": len(balance_rows),
        "expected_period_totals": {pc: {"debit_total": str(period_totals[pc]),
                                        "credit_total": str(period_totals[pc]),
                                        "imbalance": "0.00"} for pc in period_codes},
        "expected_net_debit_total": {pc: str(net_debit_totals.get(pc, Decimal("0.00")))
                                     for pc in period_codes},
    }
    summary["expected_final_journal_lines"] = summary["expected_final_vouchers"] * 2
    return {
        "docs": doc_rows, "accounts": account_rows, "periods": period_rows, "fx": fx_rows,
        "vouchers": voucher_rows, "lines": line_rows, "balance": balance_rows,
        "audit": audit_rows, "summary": summary, "period_codes": period_codes,
    }


def seed(dsn: str | None = None, redis_url: str | None = None, reset: bool = True,
         summary_path: str | None = None) -> dict:
    dsn = dsn or config.pg_dsn()
    redis_url = redis_url or config.redis_url()
    data = build_dataset()
    schema_sql = (os.path.join(os.path.dirname(__file__), "schema.sql"))
    with open(schema_sql, "r", encoding="utf-8") as fh:
        ddl = fh.read()

    conn = psycopg.connect(dsn)
    try:
        with conn.cursor() as cur:
            if reset:
                cur.execute("DROP SCHEMA IF EXISTS public CASCADE")
                cur.execute("CREATE SCHEMA public")
            cur.execute(ddl)
            copy_rows(cur, "currency", ["code", "display_name", "minor_units"],
                      [(c[0], c[1], c[2]) for c in CURRENCIES])
            copy_rows(cur, "account", ["account_id", "code", "name", "account_type", "active"],
                      data["accounts"])
            copy_rows(cur, "period", ["period_code", "period_start", "period_end", "status",
                                      "close_version", "closed_at", "reopened_at"], data["periods"])
            copy_rows(cur, "fx_rate", ["currency_code", "version", "effective_from", "effective_to",
                                       "rate", "source"], data["fx"])
            copy_rows(cur, "approver", ["approver_id", "display_name", "role", "active"], APPROVERS)
            copy_rows(cur, "source_document", ["doc_id", "doc_no", "period_code", "currency_code",
                                               "doc_date", "amount_orig", "debit_account_id",
                                               "credit_account_id", "description"], data["docs"])
            copy_rows(cur, "voucher", ["voucher_id", "voucher_no", "period_code", "source_doc_id",
                                       "source_line", "currency_code", "amount_orig", "rate",
                                       "amount_base", "batch_id", "status", "created_at"],
                      data["vouchers"])
            copy_rows(cur, "journal_line", ["voucher_id", "account_id", "dc", "amount"], data["lines"])
            copy_rows(cur, "account_balance", ["period_code", "account_id", "debit_total",
                                               "credit_total", "net_signed"], data["balance"])
            copy_rows(cur, "audit_log", ["created_at", "actor", "action", "period_code", "entity",
                                         "detail"],
                      [(r[0], r[1], r[2], r[3], r[4], json.dumps(r[5], ensure_ascii=False))
                       for r in data["audit"]])
            cur.execute("SELECT setval(pg_get_serial_sequence(%s, %s), %s, true)",
                        ("voucher", "voucher_id", DUP_LAST_VOUCHER_NO))
            cur.execute("INSERT INTO sequence_state (name, last_value) VALUES (%s, %s)",
                        ("voucher_no", N_DOCS))
            for lock_name, holder, acquired, heartbeat in STALE_LOCKS:
                cur.execute("INSERT INTO batch_lock (lock_name, holder, acquired_at, heartbeat_at) "
                            "VALUES (%s, %s, %s, %s)", (lock_name, holder, acquired, heartbeat))
            # Simulate a unique index left invalid by an interrupted concurrent rebuild.
            cur.execute("UPDATE pg_index SET indisvalid = false, indisready = false "
                        "WHERE indexrelid = %s::regclass", ("ux_voucher_no",))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    r = redis_lib.Redis.from_url(redis_url, decode_responses=True)
    for key in r.scan_iter("finmid:*"):
        r.delete(key)
    for lock_name, holder, acquired, heartbeat in STALE_LOCKS:
        r.set(f"finmid:lock:{lock_name}", json.dumps({"holder": holder, "heartbeat_at": heartbeat.isoformat()}),
              ex=604800)

    summary = data["summary"]
    if summary_path:
        with open(summary_path, "w", encoding="utf-8") as fh:
            json.dump(summary, fh, ensure_ascii=False, indent=2, sort_keys=True)
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", default=None)
    parser.add_argument("--redis-url", default=None)
    parser.add_argument("--summary", default=None)
    parser.add_argument("--no-reset", action="store_true")
    args = parser.parse_args()
    summary = seed(dsn=args.dsn, redis_url=args.redis_url, reset=not args.no_reset,
                   summary_path=args.summary)
    print(json.dumps({k: v for k, v in summary.items() if k != "expected_period_totals"},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())