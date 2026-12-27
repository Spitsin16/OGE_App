from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial
from backend.app.models.task_attempt import (
    AttemptMode,
    ExamTaskResult,
    TaskAttempt,
    TaskItemAnswer,
)
from backend.app.models.training import Training
from backend.app.models.user import User
from backend.app.service.daily_plan import DailyPlanService
from backend.app.utils.max_score import get_max_score

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)


async def add_user(db, email):
    user = User(email=email, password_hash="unused-in-test")
    db.add(user)
    await db.flush()
    return user.id


async def add_group(db, task_type="grammar_20_28", numbers=(20,), audio=False, slots=1):
    task = Task(exam_part="written", task_type=task_type, instruction="Practice")
    db.add(task)
    await db.flush()
    if audio:
        db.add(
            TaskMaterial(
                task_id=task.id,
                material_type="audio",
                file_path="media/listening/test.mp3",
            )
        )
    entries = []
    for index, number in enumerate(numbers):
        exam = ExamTask(task_id=task.id, exam_number=number)
        db.add(exam)
        await db.flush()
        for slot in range(slots):
            item = TaskItem(
                task_id=task.id,
                exam_task_id=exam.id,
                exam_number=number,
                position=index * slots + slot + 1,
                prompt="Question",
                correct_answers=["yes"],
            )
            db.add(item)
            entries.append((exam, item))
    await db.flush()
    return task.id, entries


async def add_answer(
    db, user_id, entry, answer, at=NOW, mode=AttemptMode.free_practice
):
    exam, item = entry
    attempt = TaskAttempt(
        user_id=user_id, task_id=exam.task_id, created_at=at, mode=mode
    )
    db.add(attempt)
    await db.flush()
    result = ExamTaskResult(
        attempt_id=attempt.id,
        exam_task_id=exam.id,
        score=int(answer == "yes"),
        max_score=get_max_score(exam.exam_number),
    )
    db.add(result)
    await db.flush()
    for question in await db.scalars(
        select(TaskItem).where(TaskItem.exam_task_id == exam.id)
    ):
        submitted = answer if question.id == item.id else None
        db.add(
            TaskItemAnswer(
                exam_task_result_id=result.id,
                task_item_id=question.id,
                answer=submitted,
                is_correct=None if submitted is None else submitted == "yes",
            )
        )
    return attempt.id


async def build(db, user_id, minutes, at=NOW):
    return await DailyPlanService(db).preview(
        user_id, minutes=minutes, as_of=at, review_after=timedelta(days=7)
    )


@pytest.mark.parametrize("minutes", [15, 30, 60])
async def test_daily_preview_keeps_grouped_audio_whole_and_fits_budget(
    db_session, minutes
):
    user_id = await add_user(db_session, "planner-audio@example.com")
    expected = {}
    for _ in range(8):
        group_id, entries = await add_group(
            db_session, "listening_1_4", (1, 2, 3, 4), audio=True
        )
        expected[group_id] = tuple(exam.id for exam, _ in entries)
    await add_group(db_session, "listening_1_4", (1, 2, 3, 4))
    await db_session.commit()

    preview = await build(db_session, user_id, minutes)
    assert preview == await build(db_session, user_id, minutes)
    assert [step.kind for step in preview.steps] == ["practice"]
    groups = preview.steps[0].groups
    assert len(groups) == minutes // 8
    assert all(group.exam_task_ids == expected[group.task_id] for group in groups)
    assert preview.estimated_minutes == (minutes // 8) * 8
    assert await db_session.scalar(select(func.count(Training.id))) == 0


async def test_preview_uses_new_results_and_leaves_other_users_errors_out(db_session):
    user_id = await add_user(db_session, "planner-first@example.com")
    other_id = await add_user(db_session, "planner-second@example.com")
    target_id, (target,) = await add_group(db_session)
    fresh_id, _ = await add_group(db_session)
    blank_id, (blank,) = await add_group(db_session)
    await add_answer(db_session, other_id, target, "wrong")
    await add_answer(db_session, user_id, blank, None)
    await db_session.commit()

    initial = await build(db_session, user_id, 15)
    assert [step.kind for step in initial.steps] == ["practice"]
    assert initial.steps[0].groups[0].task_id == target_id

    wrong = await add_answer(
        db_session, user_id, target, "wrong", NOW + timedelta(hours=1)
    )
    await db_session.commit()
    updated = await build(db_session, user_id, 15, NOW + timedelta(hours=1))
    practice, errors = updated.steps
    assert (practice.kind, errors.kind) == ("practice", "work_on_errors")
    assert {group.task_id for group in practice.groups} == {fresh_id, blank_id}
    assert [group.task_id for group in errors.groups] == [target_id]
    assert errors.source_attempt_id == wrong

    await add_answer(
        db_session,
        user_id,
        target,
        "yes",
        NOW + timedelta(hours=2),
        AttemptMode.training,
    )
    await db_session.commit()
    corrected = await build(db_session, user_id, 15, NOW + timedelta(hours=2))
    assert [step.kind for step in corrected.steps] == ["practice"]
    assert corrected.steps[0].groups[0].task_id == fresh_id


async def test_partial_matching_retry_keeps_other_wrong_positions_in_review(db_session):
    user_id = await add_user(db_session, "planner-partial@example.com")
    group_id, entries = await add_group(
        db_session, "listening_5", (5,), audio=True, slots=5
    )
    await add_group(db_session)
    wrong = await add_answer(
        db_session, user_id, entries[0], "wrong", NOW - timedelta(hours=2)
    )
    await add_answer(db_session, user_id, entries[1], "yes", NOW - timedelta(hours=1))
    await db_session.commit()

    preview = await build(db_session, user_id, 15)
    errors = preview.steps[1]
    assert errors.kind == "work_on_errors"
    assert errors.groups[0].task_id == group_id
    assert errors.source_attempt_id == wrong


async def test_confirmed_skill_can_get_separate_review_when_due(db_session):
    user_id = await add_user(db_session, "planner-review@example.com")
    for day in (30, 28, 26, 24, 21, 19, 17, 15, 13, 11, 9, 8, 7):
        _, entries = await add_group(db_session, numbers=(20, 21))
        for entry in entries:
            await add_answer(
                db_session, user_id, entry, "yes", NOW - timedelta(days=day)
            )
    new_grammar, _ = await add_group(db_session)
    reading, _ = await add_group(db_session, "reading_13_19", (13, 14))
    await db_session.commit()

    preview = await build(db_session, user_id, 15)
    practice, review = preview.steps
    assert (practice.kind, review.kind) == ("practice", "review")
    assert practice.groups[0].task_id == reading
    assert review.groups[0].task_id == new_grammar
    assert review.groups[0] not in practice.groups
    assert preview.estimated_minutes <= 15


async def test_empty_bank_and_invalid_budget(db_session):
    user_id = await add_user(db_session, "planner-empty@example.com")
    await db_session.commit()

    preview = await build(db_session, user_id, 15)
    assert preview.steps == ()
    assert preview.estimated_minutes == 0
    with pytest.raises(ValueError, match="15, 30 or 60"):
        await build(db_session, user_id, 10)
