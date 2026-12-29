"""Fixtures for reference-behaviour tests (not part of the judge gate)."""
import os
import subprocess
import sys
import uuid

import psycopg
import pytest

ADMIN_DSN = os.environ.get("FINMID_PG_ADMIN_DSN", "")
REDIS_URL = os.environ.get("FINMID_REDIS_URL", "redis://redis:6379/0")
SCRIPT = os.environ.get("FINMID_RECOVER_SCRIPT", "/solution/finmid_recover.py")


def _db_dsn(admin_dsn: str, name: str) -> str:
    base, _, _ = admin_dsn.rpartition("/")
    return f"{base}/{name}"


@pytest.fixture()
def fresh_db(tmp_path):
    if not ADMIN_DSN:
        pytest.skip("FINMID_PG_ADMIN_DSN is not configured")
    name = f"finmid_ref_{uuid.uuid4().hex[:10]}"
    admin = psycopg.connect(ADMIN_DSN, autocommit=True)
    admin.execute(f'CREATE DATABASE "{name}"')
    dsn = _db_dsn(ADMIN_DSN, name)
    report = tmp_path / "recovery_report.json"
    env = dict(os.environ)
    env["FINMID_PG_DSN"] = dsn
    env["FINMID_REDIS_URL"] = REDIS_URL
    env["FINMID_REPORT_PATH"] = str(report)
    seed = subprocess.run(
        [sys.executable, "-m", "finmid.seed", "--dsn", dsn, "--redis-url", REDIS_URL],
        env=env, capture_output=True, text=True, timeout=300,
    )
    assert seed.returncode == 0, seed.stdout + seed.stderr
    try:
        yield {"dsn": dsn, "env": env, "report": report}
    finally:
        admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        admin.close()


def recovery_cmd(db, extra_args=()):
    return [sys.executable, SCRIPT, "--dsn", db["dsn"], "--redis-url", REDIS_URL,
            "--report", str(db["report"]), "--approver", "A001", *extra_args]


def run_recovery(db, extra_args=()):
    return subprocess.run(recovery_cmd(db, extra_args), env=db["env"],
                          capture_output=True, text=True, timeout=300)


def query(dsn, sql, params=None):
    with psycopg.connect(dsn, autocommit=True) as conn:
        return conn.execute(sql, params).fetchall()


def golden() -> dict:
    import json
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "tests", "golden.json"), "r", encoding="utf-8") as fh:
        return json.load(fh)
