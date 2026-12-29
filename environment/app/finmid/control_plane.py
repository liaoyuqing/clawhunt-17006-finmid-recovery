"""Small FastAPI control plane for the Finmid close ledger.

It exposes health, period inspection and the approval-gated reopen/reclose
operations. It does NOT implement or trigger any repair logic.
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field

from . import config, db
from .reopen import ReopenError, reclose_period, reopen_period, utcnow, validate_approver

app = FastAPI(title="Finmid close control plane", version="1.0.0")


class ReopenRequest(BaseModel):
    approver_id: str = Field(min_length=1)
    reason: str = Field(min_length=1)
    requested_by: str = Field(default="recovery-agent", min_length=1)


class RecloseRequest(BaseModel):
    actor: str = Field(default="recovery-agent", min_length=1)


@app.get("/healthz")
def healthz():
    try:
        with db.connect(autocommit=True) as conn:
            pg_ok = conn.execute("SELECT 1").fetchone()[0] == 1
        redis_ok = bool(db.redis_client().ping())
    except Exception as exc:  # pragma: no cover - defensive
        raise HTTPException(status_code=503, detail=f"dependency failure: {exc}") from exc
    return {"status": "ok", "postgres": pg_ok, "redis": redis_ok}


@app.get("/api/periods/{period_code}")
def get_period(period_code: str):
    with db.connect(autocommit=True) as conn:
        row = conn.execute(
            "SELECT period_code, period_start, period_end, status, close_version, closed_at, reopened_at "
            "FROM period WHERE period_code = %s",
            (period_code,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="period not found")
        counts = conn.execute(
            "SELECT COUNT(*), COUNT(*) FILTER (WHERE status = %s) FROM voucher WHERE period_code = %s",
            ("reversed", period_code),
        ).fetchone()
    return {
        "period_code": row[0], "period_start": str(row[1]), "period_end": str(row[2]),
        "status": row[3], "close_version": row[4],
        "closed_at": row[5].isoformat() if row[5] else None,
        "reopened_at": row[6].isoformat() if row[6] else None,
        "voucher_count": counts[0], "reversed_voucher_count": counts[1],
    }


@app.post("/api/periods/{period_code}/reopen")
def api_reopen(period_code: str, body: ReopenRequest):
    with db.connect() as conn:
        try:
            validate_approver(conn, body.approver_id)
            result = reopen_period(conn, period_code, body.approver_id, body.reason,
                                   requested_by=body.requested_by, now=utcnow())
            conn.commit()
        except ReopenError as exc:
            conn.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "reopened", **result}


@app.post("/api/periods/{period_code}/reclose")
def api_reclose(period_code: str, body: RecloseRequest):
    with db.connect() as conn:
        try:
            result = reclose_period(conn, period_code, actor=body.actor, now=utcnow())
            conn.commit()
        except ReopenError as exc:
            conn.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"status": "closed", **result}

if __name__ == "__main__":  # pragma: no cover
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
