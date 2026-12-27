from datetime import timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from backend.app.models.audit import Audit, AuditItem, AuditSet, AuditSetItem
from backend.app.models.auth_session import AuthSession
from backend.app.models.task import ExamTask, Task
from backend.app.models.user import User
from backend.app.service.audit import AuditService
from backend.app.service.auth import AuthService

pytestmark = pytest.mark.anyio


async def seed_audit_sets(db):
    for number in range(1, 4):
        db.add(AuditSet(id=number, name=f"Set {number}"))
    await db.flush()
    position = 0
    specs = [("written", number) for number in range(1, 35) for _ in range(2)]
    specs += [("written", 35)] + [("oral", number) for number in range(1, 4)]
    for part, exam_number in specs:
        position += 1
        task = Task(exam_part=part, task_type="test", instruction="test")
        db.add(task)
        await db.flush()
        exam = ExamTask(task_id=task.id, exam_number=exam_number)
        db.add(exam)
        await db.flush()
        for set_id in range(1, 4):
            db.add(
                AuditSetItem(
                    audit_set_id=set_id, exam_task_id=exam.id, position=position
                )
            )
    await db.commit()


async def test_registration_creates_user_session_and_72_audit_items(client, db_session):
    await seed_audit_sets(db_session)
    response = await client.post(
        "/auth/register",
        json={"email": "real-audit@example.com", "password": "strong-password"},
    )
    assert response.status_code == 201, response.text
    user_id = response.json()["user"]["id"]
    user = await db_session.get(User, user_id)
    session = await db_session.scalar(
        select(AuthSession).where(AuthSession.user_id == user_id)
    )
    audit = await db_session.scalar(select(Audit).where(Audit.user_id == user_id))
    assert user is not None and session is not None and audit is not None
    assert audit.set_number in (1, 2, 3) and audit.status == "in_progress"
    assert audit.ends_at - audit.started_at == timedelta(days=3)
    assert (
        await db_session.scalar(
            select(func.count(AuditItem.id)).where(AuditItem.audit_id == audit.id)
        )
        == 72
    )


async def test_registration_rolls_back_when_no_sets(client, db_session):
    response = await client.post(
        "/auth/register",
        json={"email": "no-set@example.com", "password": "strong-password"},
    )
    assert response.status_code == 503
    for model in (User, AuthSession, Audit, AuditItem):
        assert await db_session.scalar(select(func.count(model.id))) == 0


async def test_registration_rolls_back_when_audit_flush_fails(
    client, db_session, monkeypatch
):
    async def fail_audit(self, user_id):
        self.db.add(
            Audit(
                user_id=user_id,
                set_number=1,
                status="in_progress",
                started_at=None,
                ends_at=None,
            )
        )
        await self.db.flush()

    monkeypatch.setattr(AuditService, "create_audit", fail_audit)
    with pytest.raises(IntegrityError):
        await client.post(
            "/auth/register",
            json={"email": "audit-failure@example.com", "password": "strong-password"},
        )
    for model in (User, AuthSession, Audit, AuditItem):
        assert await db_session.scalar(select(func.count(model.id))) == 0


async def test_failed_registration_does_not_reserve_email(client, db_session):
    payload = {"email": "retry@example.com", "password": "strong-password"}
    failed = await client.post("/auth/register", json=payload)
    assert failed.status_code == 503
    await seed_audit_sets(db_session)
    success = await client.post("/auth/register", json=payload)
    assert success.status_code == 201, success.text


async def test_unrelated_integrity_error_is_not_misreported_as_email(
    db_session, monkeypatch
):
    async def fail_audit(self, user_id):
        self.db.add(
            Audit(
                user_id=user_id,
                set_number=1,
                status="in_progress",
                started_at=None,
                ends_at=None,
            )
        )
        await self.db.flush()

    monkeypatch.setattr(AuditService, "create_audit", fail_audit)
    with pytest.raises(IntegrityError):
        await AuthService(db_session).register(
            "different-integrity@example.com", "strong-password"
        )
    assert await db_session.scalar(select(func.count(User.id))) == 0


@pytest.mark.parametrize("chosen_set", [1, 2, 3])
async def test_registration_assigns_exact_selected_set(
    client, db_session, monkeypatch, chosen_set
):
    await seed_audit_sets(db_session)
    monkeypatch.setattr(
        "backend.app.service.audit.randint", lambda low, high: chosen_set
    )
    response = await client.post(
        "/auth/register",
        json={"email": f"set-{chosen_set}@example.com", "password": "strong-password"},
    )
    assert response.status_code == 201, response.text
    user_id = response.json()["user"]["id"]
    audit = await db_session.scalar(select(Audit).where(Audit.user_id == user_id))
    assert audit.set_number == chosen_set
    expected = set(
        (
            await db_session.scalars(
                select(AuditSetItem.exam_task_id).where(
                    AuditSetItem.audit_set_id == chosen_set
                )
            )
        ).all()
    )
    actual = set(
        (
            await db_session.scalars(
                select(AuditItem.suggested_exam_task_id).where(
                    AuditItem.audit_id == audit.id
                )
            )
        ).all()
    )
    assert len(expected) == 72 and actual == expected
    details = await client.get(
        "/audit/check_tasks",
        headers={"Authorization": f"Bearer {response.json()['access_token']}"},
    )
    assert details.status_code == 200 and details.json()["total_tasks"] == 72


async def test_incomplete_selected_set_rolls_back_registration(
    client, db_session, monkeypatch
):
    await seed_audit_sets(db_session)
    one = await db_session.scalar(
        select(AuditSetItem).where(AuditSetItem.audit_set_id == 1)
    )
    await db_session.delete(one)
    await db_session.commit()
    monkeypatch.setattr("backend.app.service.audit.randint", lambda low, high: 1)
    response = await client.post(
        "/auth/register",
        json={"email": "partial-set@example.com", "password": "strong-password"},
    )
    assert response.status_code == 503
    for model in (User, AuthSession, Audit, AuditItem):
        assert await db_session.scalar(select(func.count(model.id))) == 0


async def test_email_conflict_at_flush_is_reported_correctly(
    client, db_session, monkeypatch
):
    await seed_audit_sets(db_session)
    payload = {"email": "race@example.com", "password": "strong-password"}
    assert (await client.post("/auth/register", json=payload)).status_code == 201
    original_scalar = db_session.scalar
    calls = 0

    async def simulate_stale_lookup(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return None
        return await original_scalar(*args, **kwargs)

    monkeypatch.setattr(db_session, "scalar", simulate_stale_lookup)
    response = await client.post("/auth/register", json=payload)
    assert (
        response.status_code == 409
        and response.json()["detail"] == "Email already registered"
    )
    assert await original_scalar(select(func.count(User.id))) == 1
    assert await original_scalar(select(func.count(Audit.id))) == 1


async def test_commit_failure_rolls_back_registration(client, db_session, monkeypatch):
    await seed_audit_sets(db_session)

    async def fail_commit():
        raise RuntimeError("simulated commit failure")

    monkeypatch.setattr(db_session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        await client.post(
            "/auth/register",
            json={"email": "commit-failure@example.com", "password": "strong-password"},
        )
    for model in (User, AuthSession, Audit, AuditItem):
        assert await db_session.scalar(select(func.count(model.id))) == 0


async def test_registered_audit_finishes_with_only_graded_points(client, db_session):
    from datetime import UTC, datetime

    from backend.app.models.task import TaskItem

    await seed_audit_sets(db_session)
    registration = await client.post(
        "/auth/register", json={"email": "audit-summary@example.com", "password": "strong-password"}
    )
    assert registration.status_code == 201
    headers = {"Authorization": f"Bearer {registration.json()['access_token']}"}
    current = (await client.get("/audit/check_tasks", headers=headers)).json()
    assert current["summary"] is None
    item = next(i for i in current["items"] if i["exam_part"] == "written" and i["exam_number"] == 20)
    task = await db_session.get(Task, item["task_id"])
    task.task_type = "grammar_20_28"
    question = TaskItem(task_id=task.id, exam_task_id=item["exam_task_id"], exam_number=20,
                        position=1, prompt="She ... yesterday.", correct_answers=["went"])
    db_session.add(question)
    audit = await db_session.get(Audit, current["audit_id"])
    audit.started_at = datetime.now(UTC) - timedelta(days=6)
    audit.ends_at = audit.started_at + timedelta(days=3)
    await db_session.commit()
    assert (await client.get("/audit/check_tasks", headers=headers)).json()["status"] == "waiting_for_answer"
    answer = await client.post("/answer_task/answer", headers=headers, json={
        "task_id": task.id, "exam_task_id": item["exam_task_id"],
        "answers": [{"task_item_id": question.id, "answer": "went"}],
    })
    assert answer.status_code == 200, answer.text
    result = (await client.get("/audit/check_tasks", headers=headers)).json()
    assert result["status"] == "completed" and result["completed_tasks"] == 1
    sections = result["summary"]["sections"]
    assert sum(s["total_tasks"] for s in sections) == 72
    assert sum(s["graded_tasks"] for s in sections) == 1
    assert sum(s["score"] for s in sections) == sum(s["max_score"] for s in sections) == 1
