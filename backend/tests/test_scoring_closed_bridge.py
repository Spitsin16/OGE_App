"""Integration with existing answer API and a disposable PostgreSQL test DB."""
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select, update

from backend.app.models.audit import Audit, AuditItem
from backend.app.models.task import ExamTask, Task, TaskContentSource, TaskItem
from backend.app.models.task_attempt import ExamTaskResult, TaskAttempt, TaskItemAnswer
from backend.app.scoring.closed_adapter import InvalidClosedEvidence
from backend.app.scoring.closed_repository import (
    calculate_closed_profile,
    load_closed_evidence,
)
from backend.tests.test_registration_audit import seed_audit_sets

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
async def seeded_audit_sets(db_session):
    await seed_audit_sets(db_session)


async def register(client, email):
    response = await client.post("/auth/register", json={"email": email, "password": "strong-password"})
    assert response.status_code == 201, response.text
    return response.json()


async def make_task(db, skill="grammar_20_28", number=20, count=1, sha=None):
    task = Task(exam_part="written", task_type=skill, instruction="Synthetic test")
    db.add(task)
    await db.flush()
    exam = ExamTask(task_id=task.id, exam_number=number)
    db.add(exam)
    await db.flush()
    items = [TaskItem(task_id=task.id, exam_task_id=exam.id, exam_number=number,
                      position=i+11, prompt="Synthetic", correct_answers=["yes"])
             for i in range(count)]
    db.add_all(items)
    if sha:
        db.add(TaskContentSource(task_id=task.id, source="synthetic", external_id=str(task.id),
                                 content_sha256=sha, review_data={}))
    await db.commit()
    return task, exam, items


async def submit(client, user, task, exam, items, values, **extra):
    response = await client.post(
        "/answer_task/answer", headers={"Authorization": f"Bearer {user['access_token']}"},
        json={"task_id": task.id, "exam_task_id": exam.id,
              "answers": [{"task_item_id": item.id, "answer": value}
                          for item, value in zip(items, values)], **extra},
    )
    assert response.status_code == 200, response.text


async def counts(db):
    return tuple([await db.scalar(select(func.count(model.id)))
                  for model in (TaskAttempt, ExamTaskResult, TaskItemAnswer)])


@pytest.mark.parametrize("submitted_as_audit", [True, False])
async def test_real_audit_and_free_attempt_count_once_and_isolate_users(
    client, db_session, submitted_as_audit
):
    user = await register(client, "engine-first@example.com")
    other = await register(client, "engine-second@example.com")
    uid = user["user"]["id"]
    task, exam, items = await make_task(db_session, sha="a"*64)
    audit = await db_session.scalar(select(Audit).where(Audit.user_id == uid))
    item = await db_session.scalar(
        select(AuditItem)
        .where(
            AuditItem.audit_id == audit.id,
            AuditItem.exam_part == "written",
            AuditItem.exam_number == exam.exam_number,
        )
        .order_by(AuditItem.id)
        .limit(1)
    )
    suggested_exam = await db_session.get(ExamTask, item.suggested_exam_task_id)
    suggested_task = await db_session.get(Task, suggested_exam.task_id)
    suggested_task.task_type = task.task_type
    await db_session.commit()
    context = {"audit_item_id": item.id} if submitted_as_audit else {}
    await submit(client, user, task, exam, items, ["wrong"], **context)
    await submit(client, user, task, exam, items, ["yes"])
    await submit(client, other, task, exam, items, ["yes"])

    now = datetime.now(UTC)
    before = await counts(db_session)
    evidence = await load_closed_evidence(db_session, uid, as_of=now)
    assert len(evidence) == 2
    assert [ev.mode for ev in evidence] == [
        "audit" if submitted_as_audit else "free_practice", "free_practice"
    ]
    await db_session.refresh(item)
    assert item.attempt_id == evidence[0].attempt_id
    profile = await calculate_closed_profile(db_session, uid, as_of=now)
    skill = profile.by_skill["grammar_20_28"]
    assert skill.performance == 0.0
    assert skill.evidence_count == 1
    assert skill.signal == "collect_evidence"
    assert dict(skill.exclusions)["repeat"] == 1
    assert (await calculate_closed_profile(db_session, other["user"]["id"], as_of=now)
            ).by_skill["grammar_20_28"].performance == 100.0
    assert all(profile.by_skill[key].performance is None for key in
               ("writing_35", "speaking_1", "speaking_2", "speaking_3"))
    assert not await load_closed_evidence(db_session, uid, as_of=now - timedelta(days=1))
    assert await counts(db_session) == before == (3, 3, 3)


@pytest.mark.parametrize("skill,number,size", [
    ("listening_1_4", 1, 1), ("listening_5", 5, 5), ("listening_6_11", 6, 1),
    ("reading_12", 12, 6), ("reading_13_19", 13, 1), ("grammar_20_28", 20, 1),
    ("word_formation_29_34", 29, 1),
])
async def test_all_closed_skill_types(client, db_session, skill, number, size):
    user = await register(client, "engine-closed@example.com")
    task, exam, items = await make_task(db_session, skill, number, size)
    # First position wrong, remaining positions skipped.
    await submit(client, user, task, exam, items, ["wrong"])
    uid = user["user"]["id"]
    ev, = await load_closed_evidence(db_session, uid, as_of=datetime.now(UTC))
    assert ev.exam_number == number
    assert ev.task_type == skill
    assert ev.measured_max == 1 and ev.measured_score == 0
    assert ev.coverage == 1/size
    score = (await calculate_closed_profile(db_session, uid, as_of=datetime.now(UTC))).by_skill[skill]
    assert score.performance == 0.0 and score.signal == "collect_evidence"


async def test_corrupt_extra_answer_fails_closed(client, db_session):
    user = await register(client, "engine-corrupt@example.com")
    task, exam, items = await make_task(db_session)
    _, _, foreign_items = await make_task(db_session)
    await submit(client, user, task, exam, items, ["yes"])
    result = await db_session.scalar(select(ExamTaskResult))
    db_session.add(TaskItemAnswer(exam_task_result_id=result.id,
                                  task_item_id=foreign_items[0].id, answer="yes", is_correct=True))
    await db_session.commit()
    with pytest.raises(InvalidClosedEvidence, match="unrelated answer row"):
        await load_closed_evidence(db_session, user["user"]["id"], as_of=datetime.now(UTC))


async def test_completed_audit_baseline_uses_real_link_and_separates_later_practice(client, db_session):
    from backend.app.scoring.profile_repository import calculate_knowledge_profile
    from backend.app.service.daily_plan import DailyPlanService

    user = await register(client, "engine-phase@example.com")
    uid = user["user"]["id"]
    now = datetime.now(UTC)
    completed = now - timedelta(days=8)
    # The registration fixture uses a placeholder type. Audit substitution
    # matches the assigned group's type, even for an exact exam number.
    await db_session.execute(
        update(Task)
        .where(
            Task.exam_part == "written",
            Task.id.in_(select(ExamTask.task_id).where(ExamTask.exam_number.between(20, 28))),
        )
        .values(task_type="grammar_20_28")
    )
    await db_session.commit()
    # Free-practice submissions can fill an AuditItem while the audit is open.
    for index in range(4):
        task, exam, items = await make_task(db_session, number=20+index)
        await submit(client, user, task, exam, items, ["wrong"])
    audit = await db_session.scalar(select(Audit).where(Audit.user_id == uid))
    linked_ids = set((await db_session.scalars(select(AuditItem.attempt_id).where(
        AuditItem.audit_id == audit.id, AuditItem.attempt_id.is_not(None)
    ))).all())
    assert len(linked_ids) == 4
    attempts = (await db_session.scalars(select(TaskAttempt).where(TaskAttempt.user_id == uid))).all()
    assert linked_ids == {attempt.id for attempt in attempts}
    assert all(a.mode.value == "free_practice" for a in attempts)
    for attempt in attempts:
        attempt.created_at = completed - timedelta(hours=1)
    audit.status = "completed"
    audit.completed_at = completed
    await db_session.commit()
    assert (await calculate_closed_profile(db_session, uid, as_of=completed-timedelta(seconds=1))).audit_completed_at is None

    for index in range(16):
        task, exam, items = await make_task(db_session, number=20+index%9)
        await submit(client, user, task, exam, items, ["yes"])
        attempt = await db_session.scalar(select(TaskAttempt).where(TaskAttempt.task_id == task.id))
        attempt.created_at = now - timedelta(days=index//4)
        await db_session.commit()

    # Equally recent practice in another skill requires more evidence.
    words = "word_formation_29_34"
    task, exam, items = await make_task(db_session, words, 29)
    await submit(client, user, task, exam, items, ["yes"])
    attempt = await db_session.scalar(select(TaskAttempt).where(TaskAttempt.task_id == task.id))
    attempt.created_at = now
    await db_session.commit()
    new_grammar, _, _ = await make_task(db_session)
    await make_task(db_session, words, 29)
    snapshot = datetime.now(UTC)
    before = await counts(db_session)
    closed = await calculate_closed_profile(db_session, uid, as_of=snapshot)
    full = await calculate_knowledge_profile(db_session, uid, as_of=snapshot)
    skill = full.by_skill["grammar_20_28"]
    assert full.audit_completed_at == closed.audit_completed_at == completed
    assert skill == closed.by_skill["grammar_20_28"]
    assert skill.baseline_kind == "completed_audit"
    assert skill.baseline_performance == 0
    assert skill.comparison_performance == 100
    assert skill.comparison_ready and skill.signal == "verify_progress"
    assert closed.by_skill[words].signal == "collect_evidence"
    # With the baseline, both skills need verification and exam weight
    # favours grammar. Ignoring the audit would postpone it to consolidation.
    plan = await DailyPlanService(db_session).preview(
        uid, minutes=15, as_of=snapshot, review_after=timedelta(days=7)
    )
    practice = next(step for step in plan.steps if step.kind == "practice")
    assert practice.groups[0].task_id == new_grammar.id
    assert await counts(db_session) == before
