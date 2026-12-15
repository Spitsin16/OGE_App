from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import datetime, UTC, timedelta
from backend.app.models.audit import Audit, AuditItem, AuditSetItem
from random import randint
from backend.app.exceptions.exception_classes import AuditAlreadyExist

class AuditService:
    def __init__(self, db: AsyncSession):
        self.db = db
    
    async def create_audit(self, user_id: int):
        
        existing_audit = await self.db.scalar(select(Audit).where(Audit.user_id == user_id))

        if existing_audit is not None:
            raise AuditAlreadyExist("Audit alredy exist")
        
        now = datetime.now(UTC)
        set_number = randint(1,3)

        audit = Audit(user_id = user_id,
                      set_number = set_number,
                      status = "in_progress",
                      started_at = now,
                      ends_at = now + timedelta(days=3))
        
        audit_items = ( await self.db.scalars(select(AuditSetItem).where(AuditSetItem.audit_set_id == set_number).order_by(AuditSetItem.position))).all()
        
        self.db.add(audit)
        await self.db.flush()
        await self.db.commit()

        return audit_items