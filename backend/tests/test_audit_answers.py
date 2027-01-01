from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.audit import Audit, AuditItem
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import (
    AttemptMode,
    ExamTaskResult,
    TaskAttempt,
    TaskItemAnswer,
)

pytestmark = pytest.mark.anyio


async def register(client: AsyncClient, email: str) -> dict:
    response = await client.post(
        "/auth/register",
        json={"email": email, "password": "strong-password"},
    )
    assert response.status_code == 201
    return response.json()


def headers(user: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {user['access_token']}"}


async def make_exam(db: AsyncSession, number=20, task_type="grammar_20_28"):
    task = Task(exam_part="written", task_type=task_type, instruction="Fill in the gap")
    db.add(task)
    await db.flush()

    exam = ExamTask(task_id=task.id, exam_number=number)
    db.add(exam)
    await db.flush()

    question = TaskItem(
        task_id=task.id,
        exam_task_id=exam.id,
        exam_number=number,
        position=1,
        prompt="She ... to school yesterday.",
        correct_answers=["went"],
    )
    db.add(question)
    await db.commit()
    return task, exam, question


async def make_audit_item(
    db: AsyncSession,
    user_id: int,
    exam: ExamTask,
    *,
    status: str = "in_progress",
    expired: bool = False,
):
    now = datetime.now(UTC)
    audit = Audit(
        user_id=user_id,
        set_number=1,
        status=status,
        started_at=now - timedelta(days=6) if expired else now,
        ends_at=now - timedelta(days=3) if expired else now + timedelta(days=3),
    )
    db.add(audit)
    await db.flush()

    audit_item = AuditItem(
        audit_id=audit.id,
        exam_part="written",
        exam_number=exam.exam_number,
        suggested_exam_task_id=exam.id,
    )
    db.add(audit_item)
    await db.commit()
    return audit, audit_item


def payload(task: Task, exam: ExamTask, question: TaskItem, audit_item_id: int | None):
    body = {
        "task_id": task.id,
        "exam_task_id": exam.id,
        "answers": [{"task_item_id": question.id, "answer": "went"}],
    }
    if audit_item_id is not None:
        body["audit_item_id"] = audit_item_id
    return body


async def counts(db: AsyncSession) -> tuple[int, int, int]:
    values = []
    for model in (TaskAttempt, ExamTaskResult, TaskItemAnswer):
        values.append(await db.scalar(select(func.count(model.id))))
    return tuple(values)



async def test_repeated_audit_answer_is_rejected(client: AsyncClient, db_session: AsyncSession):
    user = await register(client, "audit-repeat@example.com")
    task, exam, question = await make_exam(db_session)
    _, audit_item = await make_audit_item(db_session, user["user"]["id"], exam)
    body = payload(task, exam, question, audit_item.id)

    first = await client.post("/answer_task/answer", headers=headers(user), json=body)
    second = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert first.status_code == 200
    assert second.status_code in (400, 409)
    assert await counts(db_session) == (1, 1, 1)


async def test_another_users_audit_item_cannot_be_submitted(client: AsyncClient, db_session: AsyncSession):
    owner = await register(client, "audit-owner@example.com")
    stranger = await register(client, "audit-stranger@example.com")
    task, exam, question = await make_exam(db_session)
    _, audit_item = await make_audit_item(db_session, owner["user"]["id"], exam)

    response = await client.post(
        "/answer_task/answer", headers=headers(stranger),
        json=payload(task, exam, question, audit_item.id),
    )
    assert response.status_code in (400, 404)
    assert await counts(db_session) == (0, 0, 0)


async def test_wrong_exam_task_does_not_count(client: AsyncClient, db_session: AsyncSession):
    user = await register(client, "audit-wrong-task@example.com")
    _, first_exam, _ = await make_exam(db_session)
    other_task, other_exam, other_question = await make_exam(db_session)
    other_exam.exam_number = 21
    other_question.exam_number = 21
    await db_session.commit()
    _, audit_item = await make_audit_item(db_session, user["user"]["id"], first_exam)

    response = await client.post(
        "/answer_task/answer", headers=headers(user),
        json=payload(other_task, other_exam, other_question, audit_item.id),
    )
    assert response.status_code == 400
    assert await counts(db_session) == (0, 0, 0)


@pytest.mark.parametrize(
    "status,expired",
    [("completed", False), ("in_progress", True), ("waiting_for_answer", True)],
)
async def test_closed_or_expired_audit_rejects_answer(
    client: AsyncClient, db_session: AsyncSession, status: str, expired: bool
):
    user = await register(client, f"audit-{status}-{expired}@example.com")
    task, exam, question = await make_exam(db_session)
    _, audit_item = await make_audit_item(
        db_session, user["user"]["id"], exam, status=status, expired=expired
    )

    response = await client.post(
        "/answer_task/answer", headers=headers(user),
        json=payload(task, exam, question, audit_item.id),
    )
    assert response.status_code == 400
    assert await counts(db_session) == (0, 0, 0)


async def test_training_and_audit_cannot_be_used_together(client: AsyncClient, db_session: AsyncSession):
    user = await register(client, "audit-double-mode@example.com")
    task, exam, question = await make_exam(db_session)
    _, audit_item = await make_audit_item(db_session, user["user"]["id"], exam)
    body = payload(task, exam, question, audit_item.id)
    body["training_item_id"] = 99999

    response = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert response.status_code == 400
    assert await counts(db_session) == (0, 0, 0)


async def test_without_audit_id_remains_free_practice(client: AsyncClient, db_session: AsyncSession):
    user = await register(client, "audit-free-practice@example.com")
    task, exam, question = await make_exam(db_session)
    response = await client.post(
        "/answer_task/answer", headers=headers(user),
        json=payload(task, exam, question, None),
    )
    assert response.status_code == 200
    attempt = await db_session.scalar(select(TaskAttempt))
    assert attempt.mode.value == "free_practice"
    assert await counts(db_session) == (1, 1, 1)


async def test_commit_failure_rolls_back_audit_link_and_attempt(
    client: AsyncClient, db_session: AsyncSession, monkeypatch
):
    user = await register(client, "audit-rollback@example.com")
    task, exam, question = await make_exam(db_session)
    _, audit_item = await make_audit_item(db_session, user["user"]["id"], exam)

    async def fail_commit():
        raise RuntimeError("simulated audit commit failure")

    monkeypatch.setattr(db_session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="simulated audit commit failure"):
        await client.post(
            "/answer_task/answer", headers=headers(user),
            json=payload(task, exam, question, audit_item.id),
        )

    assert await counts(db_session) == (0, 0, 0)
    await db_session.refresh(audit_item)
    assert audit_item.attempt_id is None


async def test_free_practice_prefers_same_number_within_task_type(client, db_session):
    user = await register(client, "audit-alternative@example.com")
    _, fallback, _ = await make_exam(db_session, number=21)
    _, suggested, _ = await make_exam(db_session)
    task, exam, question = await make_exam(db_session)
    audit, first = await make_audit_item(db_session, user["user"]["id"], fallback)
    matching_number = AuditItem(
        audit_id=audit.id, exam_part="written", exam_number=20, suggested_exam_task_id=suggested.id
    )
    db_session.add(matching_number)
    await db_session.commit()

    response = await client.post("/answer_task/answer", headers=headers(user), json=payload(task, exam, question, None))
    assert response.status_code == 200, response.text
    await db_session.refresh(first)
    await db_session.refresh(matching_number)
    assert first.attempt_id is None
    assert matching_number.attempt_id is not None
    attempt = await db_session.get(TaskAttempt, matching_number.attempt_id)
    assert attempt.mode == AttemptMode.free_practice


async def test_free_practice_of_different_task_type_leaves_audit_slot_open(client, db_session):
    user = await register(client, "audit-other-type@example.com")
    _, suggested, _ = await make_exam(db_session)
    task, exam, question = await make_exam(db_session, number=29, task_type="word_formation_29_34")
    _, item = await make_audit_item(db_session, user["user"]["id"], suggested)

    response = await client.post("/answer_task/answer", headers=headers(user), json=payload(task, exam, question, None))
    assert response.status_code == 200, response.text
    await db_session.refresh(item)
    assert item.attempt_id is None
    assert await counts(db_session) == (1, 1, 1)


async def test_empty_audit_answer_does_not_count(client, db_session):
    user = await register(client, "audit-empty@example.com")
    task, exam, question = await make_exam(db_session)
    _, item = await make_audit_item(db_session, user["user"]["id"], exam)
    body = payload(task, exam, question, item.id)
    body["answers"] = []
    response = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert response.status_code == 400
    await db_session.refresh(item)
    assert item.attempt_id is None and await counts(db_session) == (0, 0, 0)


async def test_first_free_answer_after_day_five_stays_outside_audit(client, db_session):
    user = await register(client, "audit-first-after-expiry@example.com")
    task, exam, question = await make_exam(db_session)
    audit, item = await make_audit_item(db_session, user["user"]["id"], exam, expired=True)
    response = await client.post("/answer_task/answer", headers=headers(user), json=payload(task, exam, question, None))
    assert response.status_code == 200, response.text
    await db_session.refresh(audit)
    await db_session.refresh(item)
    assert audit.status == "completed"
    assert audit.completed_at == audit.started_at + timedelta(days=5)
    assert item.attempt_id is None
    assert await counts(db_session) == (1, 1, 1)
    assert await db_session.scalar(select(TaskAttempt.mode)) == AttemptMode.free_practice


async def test_legacy_waiting_audit_closes_once_without_an_answer(client, db_session):
    user = await register(client, "audit-waiting@example.com")
    task, exam, _ = await make_exam(db_session)
    audit, _ = await make_audit_item(
        db_session, user["user"]["id"], exam, status="waiting_for_answer", expired=True
    )
    for _ in range(2):
        response = await client.get("/audit/check_tasks", headers=headers(user))
        assert response.status_code == 200
        data = response.json()
        assert data["status"] == "completed" and data["completed_tasks"] == 0
        assert data["items"][0]["task_id"] == task.id
        assert not data["items"][0]["is_completed"]
        await db_session.refresh(audit)
        assert audit.completed_at == audit.ends_at == audit.started_at + timedelta(days=5)
    assert await counts(db_session) == (0, 0, 0)


async def test_free_practice_of_other_number_fills_only_one_slot_of_same_type(client, db_session):
    user = await register(client, "audit-repeat-exam@example.com")
    task, exam, question = await make_exam(db_session, number=24)
    _, suggested, _ = await make_exam(db_session, number=23)
    _, alternative, _ = await make_exam(db_session, number=22)
    audit, first = await make_audit_item(db_session, user["user"]["id"], suggested)
    second = AuditItem(
        audit_id=audit.id, exam_part="written", exam_number=22, suggested_exam_task_id=alternative.id
    )
    db_session.add(second)
    await db_session.commit()

    body = payload(task, exam, question, None)
    response = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert response.status_code == 200, response.text
    await db_session.refresh(first)
    await db_session.refresh(second)
    assert first.attempt_id is not None and second.attempt_id is None

    retry = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert retry.status_code == 200, retry.text
    await db_session.refresh(second)
    assert second.attempt_id is None


async def test_wrong_answer_counts_in_audit(client, db_session):
    user = await register(client, "audit-wrong-answer@example.com")
    task, exam, question = await make_exam(db_session)
    _, item = await make_audit_item(db_session, user["user"]["id"], exam)
    body = payload(task, exam, question, item.id)
    body["answers"][0]["answer"] = "wrong"
    result = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert result.status_code == 200 and result.json()["total_score"] == 0
    await db_session.refresh(item)
    assert item.attempt_id is not None


async def test_blank_free_practice_does_not_block_first_audit_answer(client, db_session):
    user = await register(client, "audit-blank-then-answer@example.com")
    task, exam, question = await make_exam(db_session)
    _, item = await make_audit_item(db_session, user["user"]["id"], exam)

    blank = payload(task, exam, question, None)
    blank["answers"] = []
    response = await client.post("/answer_task/answer", headers=headers(user), json=blank)
    assert response.status_code == 200, response.text
    await db_session.refresh(item)
    assert item.attempt_id is None

    response = await client.post(
        "/answer_task/answer", headers=headers(user), json=payload(task, exam, question, item.id)
    )
    assert response.status_code == 200, response.text
    await db_session.refresh(item)
    assert item.attempt_id is not None


async def test_training_answer_for_other_number_fills_audit_slot_of_same_type(client, db_session):
    user = await register(client, "audit-training-answer@example.com")
    _, suggested, _ = await make_exam(db_session)
    task, exam, question = await make_exam(db_session, number=24)
    audit, item = await make_audit_item(db_session, user["user"]["id"], suggested)

    created = await client.post(
        "/training/create", headers=headers(user), json={"exam_task_ids": [exam.id]}
    )
    assert created.status_code == 200, created.text
    training_item_id = created.json()["items"][0]["id"]
    body = payload(task, exam, question, None)
    body["training_item_id"] = training_item_id
    response = await client.post("/answer_task/answer", headers=headers(user), json=body)
    assert response.status_code == 200, response.text

    await db_session.refresh(item)
    attempt = await db_session.get(TaskAttempt, item.attempt_id)
    assert attempt.mode is AttemptMode.training
    assert attempt.training_item_id == training_item_id
    await db_session.refresh(audit)
    assert audit.status == "completed"
