from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.audit import Audit, AuditItem

INITIAL_PERIOD = timedelta(days=3)
MAX_PERIOD = timedelta(days=5)
MIN_COMPLETED_AT_DAY_THREE = 22


async def count_completed_positions(db: AsyncSession, audit_id: int) -> int:
    return await db.scalar(
        select(func.count(AuditItem.id)).where(
            AuditItem.audit_id == audit_id, AuditItem.attempt_id.is_not(None)
        )
    )


def complete_audit(audit: Audit, *, at: datetime) -> None:
    audit.status = "completed"
    audit.completed_at = at


def advance_audit(audit: Audit, completed: int, *, now: datetime) -> None:
    """Apply the deadline rule while the caller holds the audit row lock."""
    if audit.status == "completed" or now < audit.ends_at:
        return

    final_deadline = audit.started_at + MAX_PERIOD
    if audit.ends_at < final_deadline and completed < MIN_COMPLETED_AT_DAY_THREE:
        audit.ends_at = final_deadline
        if now < final_deadline:
            audit.status = "in_progress"
            return

    if completed:
        complete_audit(audit, at=audit.ends_at)
    else:
        audit.status = "waiting_for_answer"
