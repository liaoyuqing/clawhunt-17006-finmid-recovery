"""Approval workflow for reopening and reclosing an accounting period.

The control plane API and any batch tool share this module so that the
segregation-of-duties rules are enforced in exactly one place.
"""
import json
from datetime import datetime, timezone


class ReopenError(Exception):
    """Raised when a reopen/reclose request violates the approval policy."""


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def validate_approver(conn, approver_id: str) -> dict:
    row = conn.execute(
        "SELECT approver_id, display_name, role, active FROM approver WHERE approver_id = %s",
        (approver_id,),
    ).fetchone()
    if row is None:
        raise ReopenError(f"unknown approver: {approver_id}")
    if row[2] != "period_controller" or not row[3]:
        raise ReopenError(
            f"approver {approver_id} is not an active period_controller (role={row[2]}, active={row[3]})"
        )
    return {"approver_id": row[0], "display_name": row[1], "role": row[2]}


def _audit(conn, actor: str, action: str, period_code: str, entity: str, detail: dict, now: datetime):
    conn.execute(
        "INSERT INTO audit_log (created_at, actor, action, period_code, entity, detail) "
        "VALUES (%s, %s, %s, %s, %s, %s::jsonb)",
        (now, actor, action, period_code, entity, json.dumps(detail, ensure_ascii=False, default=str)),
    )


def reopen_period(conn, period_code: str, approver_id: str, reason: str,
                  requested_by: str = "recovery-agent", now: datetime | None = None) -> dict:
    """Insert an approved reopen record and move a closed period to reopened."""
    now = now or utcnow()
    if not reason or not reason.strip():
        raise ReopenError("a non-empty reason is required to reopen a closed period")
    validate_approver(conn, approver_id)
    row = conn.execute(
        "SELECT status, close_version FROM period WHERE period_code = %s FOR UPDATE",
        (period_code,),
    ).fetchone()
    if row is None:
        raise ReopenError(f"unknown period: {period_code}")
    if row[0] != "closed":
        raise ReopenError(f"period {period_code} is {row[0]}, reopen requires closed")
    conn.execute(
        "INSERT INTO period_reopen (period_code, requested_by, reason, approver_id, approved_at, close_version_before) "
        "VALUES (%s, %s, %s, %s, %s, %s)",
        (period_code, requested_by, reason.strip(), approver_id, now, row[1]),
    )
    conn.execute(
        "UPDATE period SET status = %s, reopened_at = %s WHERE period_code = %s",
        ("reopened", now, period_code),
    )
    _audit(conn, requested_by, "period_reopen", period_code, "period",
           {"approver_id": approver_id, "reason": reason.strip(), "close_version_before": row[1]}, now)
    return {"period_code": period_code, "approver_id": approver_id, "close_version_before": row[1]}


def reclose_period(conn, period_code: str, actor: str = "recovery-agent",
                   now: datetime | None = None, detail: dict | None = None) -> dict:
    """Move a reopened period back to closed and bump close_version."""
    now = now or utcnow()
    row = conn.execute(
        "SELECT status, close_version FROM period WHERE period_code = %s FOR UPDATE",
        (period_code,),
    ).fetchone()
    if row is None:
        raise ReopenError(f"unknown period: {period_code}")
    if row[0] != "reopened":
        raise ReopenError(f"period {period_code} is {row[0]}, reclose requires reopened")
    new_version = row[1] + 1
    conn.execute(
        "UPDATE period SET status = %s, closed_at = %s, close_version = %s WHERE period_code = %s",
        ("closed", now, new_version, period_code),
    )
    payload = {"close_version": new_version}
    if detail:
        payload.update(detail)
    _audit(conn, actor, "period_reclose", period_code, "period", payload, now)
    return {"period_code": period_code, "close_version": new_version}
