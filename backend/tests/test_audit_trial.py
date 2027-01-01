from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from backend.app.exceptions.exception_classes import (
    AccessDeniedError,
    AiCheckLimitError,
)
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.audit import Audit, AuditItem
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import AttemptMode, ExamTaskResult, TaskAttempt
from backend.app.service.access import AccessService
from backend.app.service.audit_lifecycle import advance_audit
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


def test_zero_answers_close_trial_at_exactly_120_hours():
    start = datetime(2026, 12, 1, 15, 30, tzinfo=UTC)
    audit = Audit(
        status="in_progress", started_at=start, ends_at=start + timedelta(hours=72)
    )
    deadline = start + timedelta(hours=120)

    advance_audit(audit, 0, now=audit.ends_at)
    assert audit.status == "in_progress" and audit.ends_at == deadline
    advance_audit(audit, 0, now=deadline - timedelta(microseconds=1))
    assert audit.status == "in_progress" and audit.completed_at is None
    advance_audit(audit, 0, now=deadline)
    assert audit.status == "completed" and audit.completed_at == deadline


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


@pytest.mark.parametrize("completed", [0, 21])
async def test_first_visit_after_day_five_does_not_restart_trial(
    client, db_session, completed
):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=5, hours=2), completed=completed
    )
    result = (await client.get("/audit/check_tasks", headers=headers(user))).json()
    assert result["status"] == "completed" and result["completed_tasks"] == completed
    if not completed:
        sections = result["summary"]["sections"]
        assert sum(row["total_tasks"] for row in sections) == 72
        assert all(row["graded_tasks"] == row["max_score"] == 0 for row in sections)
    await db_session.refresh(audit)
    assert audit.completed_at == audit.ends_at == audit.started_at + timedelta(days=5)


async def test_ai_quota_cannot_reset_on_trial_extension(client, db_session):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=3, hours=1), completed=21
    )
    db_session.add(
        AiCheckReservation(
            audit_id=audit.id, exam_part="written", exam_number=35, status="used"
        )
    )
    await db_session.commit()
    user_id = user["user"]["id"]
    with pytest.raises(AiCheckLimitError, match="already been used"):
        await AccessService(db_session).reserve_ai_check(user_id, "written", 35)
    await db_session.refresh(audit)
    assert audit.ends_at == audit.started_at + timedelta(days=5)
    assert await AccessService(db_session).reserve_ai_check(user_id, "oral", 1) is not None
    assert await db_session.scalar(select(func.count(AiCheckReservation.id))) == 2


@pytest.mark.parametrize(("days", "completed"), [(3, 22), (5, 0)])
async def test_ai_route_observes_completed_trial(client, db_session, days, completed):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=days, hours=1), completed=completed
    )
    with pytest.raises(AccessDeniedError):
        await AccessService(db_session).reserve_ai_check(user["user"]["id"], "written", 35)
    await db_session.refresh(audit)
    assert audit.status == "completed"
    assert await db_session.scalar(select(func.count(AiCheckReservation.id))) == 0
