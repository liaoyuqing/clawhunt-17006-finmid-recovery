"""Session fixtures for the judge suite: connection, golden numbers, FX oracle."""
import json
import os
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import psycopg
import pytest
import redis

GOLDEN_PATH = Path(__file__).with_name("golden.json")
REDIS_URL = os.environ.get("FINMID_REDIS_URL", "redis://redis:6379/0")
REPORT_PATH = os.environ.get("FINMID_REPORT_PATH", "/app/output/recovery_report.json")


def q2(value) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def connect():
    return psycopg.connect(os.environ["FINMID_PG_DSN"], autocommit=True)


@pytest.fixture(scope="session")
def golden():
    return json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def report_path():
    return REPORT_PATH


@pytest.fixture(scope="session")
def conn():
    connection = connect()
    yield connection
    connection.close()


@pytest.fixture(scope="session")
def rds():
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    yield client
    client.close()


@pytest.fixture(scope="session")
def effective(conn):
    """Effective rate per (period, currency): highest version whose range covers period_end."""
    periods = conn.execute("SELECT period_code, period_end FROM period").fetchall()
    fx = conn.execute(
        "SELECT currency_code, version, effective_from, effective_to, rate FROM fx_rate"
    ).fetchall()
    currencies = sorted({row[0] for row in fx})
    out = {}
    for period_code, period_end in periods:
        for currency in currencies:
            candidates = [(version, rate) for code, version, start, end, rate in fx
                          if code == currency and start <= period_end <= end]
            assert candidates, f"no effective fx rate for {currency} at {period_end}"
            out[(period_code, currency)] = max(candidates)[1]
    return out


@pytest.fixture(scope="session")
def expected_nets(conn, effective):
    """Independent oracle: signed net per (period, account) from source documents at effective rates."""
    docs = conn.execute(
        "SELECT period_code, currency_code, amount_orig, debit_account_id, credit_account_id "
        "FROM source_document"
    ).fetchall()
    nets = defaultdict(Decimal)
    for period_code, currency, amount_orig, debit_account, credit_account in docs:
        base = q2(Decimal(amount_orig) * effective[(period_code, currency)])
        nets[(period_code, debit_account)] += base
        nets[(period_code, credit_account)] -= base
    return nets
