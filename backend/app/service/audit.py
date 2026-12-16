from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from datetime import datetime, UTC, timedelta
from backend.app.models.audit import Audit, AuditItem, AuditSetItem
from random import randint
from backend.app.exceptions.exception_classes import AuditAlreadyExist, AudioNotFoundError
from backend.app.models.task import ExamTask, Task, 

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
        
        self.db.add(audit)
        await self.db.flush()
        items = []
        audit_items = (await self.db.execute(select(AuditSetItem.exam_task_id,ExamTask.exam_number,Task.exam_part)
                                             .join(ExamTask, ExamTask.id == AuditSetItem.exam_task_id)
                                             .join(Task, Task.id == ExamTask.task_id)
                                             .where(AuditSetItem.audit_set_id == set_number)
                                             .order_by(AuditSetItem.position))).all()
        
        items = []

        for exam_task_id, exam_numder, exam_part in audit_items:
            items.append(AuditItem(audit_id = audit.id,
                                   exam_part = exam_part,
                                   exam_number = exam_numder,
                                   suggested_exam_task_id = exam_task_id))
        self.db.add_all(items)
        await self.db.commit()
        return audit
    
    async def get_audit_task(self, user_id: int):
        existing_audit = await self.db.scalar(select(Audit).where(Audit.user_id == user_id))

        if existing_audit is None:
            raise AudioNotFoundError("Audit not found")
        
        audit_items = ( await self.db.scalars(select(AuditSetItem).where(AuditSetItem.audit_set_id == existing_audit.set_number).order_by(AuditSetItem.position))).all()
        
        return audit_items
            