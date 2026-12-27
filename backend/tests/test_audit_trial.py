from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from backend.app.exceptions.exception_classes import AuditAiCheckLimitError
from backend.app.models.audit import Audit, AuditAiCheck, AuditItem
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import AttemptMode, ExamTaskResult, TaskAttempt
from backend.app.service.audit_ai import reserve_audit_ai_check
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio


async def prepare_audit(client, db, *, age, completed):
    await seed_audit_sets(db)
    user = await register(client, "trial-window@example.com")
    user_id = user["user"]["id"]
    audit = await db.scalar(select(Audit).where(Audit.user_id == user_id))
    audit.started_at = datetime.now(UTC) - age
    audit.ends_at = audit.started_at + timedelta(days=3)
    slots = (
        await db.scalars(
            select(AuditItem)
            .where(AuditItem.audit_id == audit.id)
            .order_by(AuditItem.id)
        )
    ).all()
    next_slot = next(
        slot for slot in slots if slot.exam_part == "written" and slot.exam_number == 20
    )
    completed_slots = [slot for slot in slots if slot.id != next_slot.id][:completed]
    exams = {
        exam.id: exam
        for exam in (
            await db.scalars(
                select(ExamTask).where(
                    ExamTask.id.in_(
                        [slot.suggested_exam_task_id for slot in completed_slots]
                    )
                )
            )
        ).all()
    }
    attempts = [
        TaskAttempt(
            user_id=user_id,
            task_id=exams[slot.suggested_exam_task_id].task_id,
            mode=AttemptMode.audit,
            created_at=audit.started_at,
        )
        for slot in completed_slots
    ]
    db.add_all(attempts)
    await db.flush()
    for slot, attempt in zip(completed_slots, attempts, strict=True):
        slot.attempt_id = attempt.id
        db.add(
            ExamTaskResult(
                attempt_id=attempt.id,
                exam_task_id=slot.suggested_exam_task_id,
                score=0,
                max_score=1,
            )
        )

    next_exam = await db.get(ExamTask, next_slot.suggested_exam_task_id)
    next_task = await db.get(Task, next_exam.task_id)
    next_task.task_type = "grammar_20_28"
    question = TaskItem(
        task_id=next_task.id,
        exam_task_id=next_exam.id,
        exam_number=20,
        position=1,
        prompt="Yesterday they ... home.",
        correct_answers=["went"],
    )
    db.add(question)
    await db.commit()
    answer = {
        "task_id": next_task.id,
        "exam_task_id": next_exam.id,
        "audit_item_id": next_slot.id,
        "answers": [{"task_item_id": question.id, "answer": "goes"}],
    }
    return user, audit, answer


@pytest.mark.parametrize(
    ("completed", "days", "status"),
    [
        (21, 5, "in_progress"),
        (22, 3, "completed"),
    ],
)
async def test_trial_day_three_threshold(client, db_session, completed, days, status):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=3, hours=1), completed=completed
    )
    for _ in range(2):
        response = await client.get("/audit/check_tasks", headers=headers(user))
        assert response.status_code == 200
        assert response.json()["status"] == status
        assert response.json()["completed_tasks"] == completed
    await db_session.refresh(audit)
    assert audit.ends_at == audit.started_at + timedelta(days=days)
    if status == "completed":
        assert audit.completed_at == audit.ends_at
        assert sum(row["score"] for row in response.json()["summary"]["sections"]) == 0


async def test_answer_during_extension_neither_closes_nor_extends_again(
    client, db_session
):
    user, audit, answer = await prepare_audit(
        client, db_session, age=timedelta(days=3, hours=1), completed=21
    )
    response = await client.post(
        "/answer_task/answer", headers=headers(user), json=answer
    )
    assert response.status_code == 200, response.text
    result = (await client.get("/audit/check_tasks", headers=headers(user))).json()
    assert result["status"] == "in_progress" and result["completed_tasks"] == 22
    await db_session.refresh(audit)
    assert audit.ends_at == audit.started_at + timedelta(days=5)


async def test_trial_finishes_on_last_position_before_deadline(client, db_session):
    user, audit, answer = await prepare_audit(
        client, db_session, age=timedelta(hours=1), completed=71
    )
    response = await client.post(
        "/answer_task/answer", headers=headers(user), json=answer
    )
    assert response.status_code == 200, response.text
    result = (await client.get("/audit/check_tasks", headers=headers(user))).json()
    assert result["status"] == "completed" and result["completed_tasks"] == 72
    await db_session.refresh(audit)
    assert audit.completed_at < audit.ends_at


async def test_first_visit_after_day_five_does_not_restart_trial(client, db_session):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=5, hours=2), completed=21
    )
    result = (await client.get("/audit/check_tasks", headers=headers(user))).json()
    assert result["status"] == "completed" and result["completed_tasks"] == 21
    await db_session.refresh(audit)
    assert audit.completed_at == audit.ends_at == audit.started_at + timedelta(days=5)


async def test_ai_quota_cannot_reset_on_trial_extension(client, db_session):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=3, hours=1), completed=21
    )
    db_session.add(
        AuditAiCheck(
            audit_id=audit.id, exam_part="written", exam_number=35, status="used"
        )
    )
    await db_session.commit()
    user_id = user["user"]["id"]
    with pytest.raises(AuditAiCheckLimitError, match="already been used"):
        await reserve_audit_ai_check(db_session, user_id, "written", 35)
    await db_session.refresh(audit)
    assert audit.ends_at == audit.started_at + timedelta(days=5)
    assert await reserve_audit_ai_check(db_session, user_id, "oral", 1) is not None
    assert await db_session.scalar(select(func.count(AuditAiCheck.id))) == 2


async def test_ai_route_observes_completed_trial_at_day_three(client, db_session):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=3, hours=1), completed=22
    )
    assert (
        await reserve_audit_ai_check(db_session, user["user"]["id"], "written", 35)
        is None
    )
    await db_session.refresh(audit)
    assert audit.status == "completed"
    assert await db_session.scalar(select(func.count(AuditAiCheck.id))) == 0
