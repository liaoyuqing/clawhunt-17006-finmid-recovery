"""Control-plane (FastAPI) integration tests against a scratch database."""
import psycopg
import pytest

from conftest import REDIS_URL


def test_control_plane_health_period_and_approval_gate(fresh_db, monkeypatch):
    monkeypatch.setenv("FINMID_PG_DSN", fresh_db["dsn"])
    monkeypatch.setenv("FINMID_REDIS_URL", REDIS_URL)
    from fastapi.testclient import TestClient
    from finmid.control_plane import app

    client = TestClient(app)
    health = client.get("/healthz")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "postgres": True, "redis": True}

    period = client.get("/api/periods/2026-12")
    assert period.status_code == 200
    body = period.json()
    assert body["status"] == "closed" and body["close_version"] == 1
    assert body["voucher_count"] == 861

    for bad in ("A002", "A003", "A999"):
        response = client.post("/api/periods/2026-12/reopen",
                               json={"approver_id": bad, "reason": "attempt"})
        assert response.status_code == 409, (bad, response.text)
    with psycopg.connect(fresh_db["dsn"], autocommit=True) as conn:
        assert conn.execute("SELECT COUNT(*) FROM period_reopen")[0][0] == 0
        assert conn.execute("SELECT status FROM period WHERE period_code = '2026-12'")[0][0] == "closed"

    ok = client.post("/api/periods/2026-12/reopen",
                     json={"approver_id": "A001", "reason": "incident restatement",
                           "requested_by": "recovery-agent"})
    assert ok.status_code == 200, ok.text
    assert ok.json()["status"] == "reopened"
    with psycopg.connect(fresh_db["dsn"], autocommit=True) as conn:
        assert conn.execute("SELECT status FROM period WHERE period_code = '2026-12'")[0][0] == "reopened"
        assert conn.execute("SELECT COUNT(*) FROM period_reopen WHERE period_code = '2026-12'")[0][0] == 1
        actions = [row[0] for row in conn.execute(
            "SELECT action FROM audit_log WHERE period_code = '2026-12' ORDER BY id").fetchall()]
        assert "period_reopen" in actions

    closed = client.post("/api/periods/2026-12/reclose", json={"actor": "recovery-agent"})
    assert closed.status_code == 200, closed.text
    assert closed.json()["close_version"] == 2
    after = client.get("/api/periods/2026-12").json()
    assert after["status"] == "closed" and after["close_version"] == 2
    again = client.post("/api/periods/2026-12/reclose", json={"actor": "recovery-agent"})
    assert again.status_code == 409
