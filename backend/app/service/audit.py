from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from datetime import datetime, UTC, timedelta
from collections import Counter
from backend.app.models.audit import Audit, AuditItem, AuditSetItem
from random import randint
from backend.app.exceptions.exception_classes import AuditAlreadyExistError, AuditNotFoundError, InvalidTaskAnswersError, AuditConfigurationError
from sqlalchemy.exc import IntegrityError
from backend.app.models.task_attempt import TaskAttempt, ExamTaskResult, TaskItemAnswer
from backend.app.models.task import ExamTask, Task

class AuditService:
    def __init__(self, db: AsyncSession):
        self.db = db
    
    async def create_audit(self, user_id: int):
        
        existing_audit = await self.db.scalar(select(Audit).where(Audit.user_id == user_id))

        if existing_audit is not None:
            raise AuditAlreadyExistError("Audit alredy exist")
        
        now = datetime.now(UTC)
        set_number = randint(1,3)

        audit = Audit(user_id = user_id,
                      set_number = set_number,
                      status = "in_progress",
                      started_at = now,
                      ends_at = now + timedelta(days=3))
        try:
            self.db.add(audit)
            await self.db.flush()

            audit_items = (await self.db.execute(select(AuditSetItem.exam_task_id,ExamTask.exam_number,Task.exam_part)
                                             .join(ExamTask, ExamTask.id == AuditSetItem.exam_task_id)
                                             .join(Task, Task.id == ExamTask.task_id)
                                             .where(AuditSetItem.audit_set_id == set_number)
                                             .order_by(AuditSetItem.position))).all()
        
            expected = Counter({("written", number): 2 for number in range(1, 35)})
            expected[("written", 35)] = 1
            for number in range(1, 4):
                expected[("oral", number)] = 1
            actual = Counter((part, number) for _, number, part in audit_items)
            if actual != expected:
                raise AuditConfigurationError("Audit set is incomplete or invalid")

            items = []

            for exam_task_id, exam_numder, exam_part in audit_items:
                items.append(AuditItem(audit_id = audit.id,
                                    exam_part = exam_part,
                                    exam_number = exam_numder,
                                    suggested_exam_task_id = exam_task_id))
            self.db.add_all(items)
            await self.db.flush()
            return audit
        except IntegrityError as error:
            await self.db.rollback()
            constraint = getattr(error.orig, "constraint_name", None) or getattr(
                getattr(error.orig, "__cause__", None), "constraint_name", None
            )
            if constraint == "uq_audits_user_id":
                raise AuditAlreadyExistError("Audit already exists") from error
            raise
        except Exception:
            await self.db.rollback()
            raise

    async def record_attempt(self, user_id, exam_task, task, attempt, audit_item_id=None):
        audit = await self.db.scalar(
            select(Audit).where(Audit.user_id == user_id).with_for_update()
        )
        if audit is None:
            if audit_item_id is not None:
                raise InvalidTaskAnswersError("Audit item not found")
            return

        completed_count = await self.db.scalar(
            select(func.count(AuditItem.id)).where(
                AuditItem.audit_id == audit.id, AuditItem.attempt_id.is_not(None)
            )
        )
        now = datetime.now(UTC)
        if audit.status == "completed":
            if audit_item_id is not None:
                raise InvalidTaskAnswersError("Audit is completed")
            return
        if now >= audit.ends_at and completed_count:
            audit.status = "completed"
            audit.completed_at = now
            if audit_item_id is not None:
                raise InvalidTaskAnswersError("Audit has expired")
            return
        if audit.status not in ("in_progress", "waiting_for_answer"):
            if audit_item_id is not None:
                raise InvalidTaskAnswersError("Audit is not in progress")
            return

        previous_result = (
            select(ExamTaskResult.id)
            .join(TaskAttempt, TaskAttempt.id == ExamTaskResult.attempt_id)
            .where(
                TaskAttempt.user_id == user_id,
                TaskAttempt.id != attempt.id,
                ExamTaskResult.exam_task_id == exam_task.id,
                ExamTaskResult.score.is_not(None),
            )
        )
        if task.exam_part == "written":
            previous_result = previous_result.where(
                select(TaskItemAnswer.id)
                .where(
                    TaskItemAnswer.exam_task_result_id == ExamTaskResult.id,
                    TaskItemAnswer.answer.is_not(None),
                    func.btrim(TaskItemAnswer.answer) != "",
                )
                .exists()
            )
        previous = await self.db.scalar(previous_result.limit(1))
        if previous is not None:
            if audit_item_id is not None:
                raise InvalidTaskAnswersError("Task was already attempted")
            return
        candidates = (await self.db.scalars(
            select(AuditItem).where(AuditItem.audit_id == audit.id,
                AuditItem.exam_part == task.exam_part, AuditItem.exam_number == exam_task.exam_number,
                AuditItem.attempt_id.is_(None)).order_by(AuditItem.id)
        )).all()
        if audit_item_id is not None:
            selected = next((item for item in candidates if item.id == audit_item_id), None)
            if selected is None:
                raise InvalidTaskAnswersError("Audit item not found, already answered or task mismatch")
        else:
            selected = next((item for item in candidates if item.suggested_exam_task_id == exam_task.id), None)
            if selected is None and candidates:
                selected = candidates[0]
        if selected is None:
            return
        selected.attempt_id = attempt.id
        await self.db.flush()
        remaining = await self.db.scalar(select(func.count(AuditItem.id)).where(
            AuditItem.audit_id == audit.id, AuditItem.attempt_id.is_(None)
        ))
        if not remaining or now >= audit.ends_at:
            audit.status = "completed"
            audit.completed_at = now

    async def get_current_audit(self, user_id: int):
        existing_audit = await self.db.scalar(select(Audit).where(Audit.user_id == user_id).with_for_update())

        if existing_audit is None:
            raise AuditNotFoundError("Audit not found")
        
        rows = (await self.db.execute(
            select(AuditItem, ExamTask.task_id).join(ExamTask, ExamTask.id == AuditItem.suggested_exam_task_id)
            .where(AuditItem.audit_id == existing_audit.id).order_by(AuditItem.id)
        )).all()
        audit_items = [item for item, _ in rows]
        if existing_audit.status != "completed" and datetime.now(UTC) >= existing_audit.ends_at:
            if any(item.attempt_id is not None for item in audit_items):
                existing_audit.status = "completed"
                existing_audit.completed_at = datetime.now(UTC)
            else:
                existing_audit.status = "waiting_for_answer"

        completed_tasks = sum(1 for item in audit_items if item.attempt_id is not None)

        summary = None
        if existing_audit.status == "completed":
            results = (await self.db.execute(
                select(AuditItem.exam_part, Task.task_type, ExamTaskResult.score, ExamTaskResult.max_score)
                .join(ExamTask, ExamTask.id == AuditItem.suggested_exam_task_id)
                .join(Task, Task.id == ExamTask.task_id)
                .outerjoin(ExamTaskResult, ExamTaskResult.attempt_id == AuditItem.attempt_id)
                .where(AuditItem.audit_id == existing_audit.id)
                .order_by(AuditItem.id)
            )).all()
            sections = {}
            for part, task_type, score, maximum in results:
                section = sections.setdefault((part, task_type), {
                    "exam_part": part, "task_type": task_type, "total_tasks": 0,
                    "graded_tasks": 0, "score": 0, "max_score": 0,
                })
                section["total_tasks"] += 1
                if score is not None:
                    section["graded_tasks"] += 1
                    section["score"] += score
                    section["max_score"] += maximum
            summary = {"sections": list(sections.values())}

        response = {
            "audit_id": existing_audit.id,
            "status": existing_audit.status,
            "started_at": existing_audit.started_at,
            "ends_at": existing_audit.ends_at,
            "completed_at": existing_audit.completed_at,
            "total_tasks": len(audit_items),
            "completed_tasks": completed_tasks,
            "summary": summary,
            "items": [
                {
                    "id": item.id,
                    "exam_part": item.exam_part,
                    "exam_number": item.exam_number,
                    "exam_task_id": item.suggested_exam_task_id,
                    "task_id": task_id,
                    "is_completed": item.attempt_id is not None,
                }
                for item, task_id in rows
            ],
        }
        await self.db.commit()
        return response
