import json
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
from backend.app.schemas.theory import load_theory_lessons
from backend.app.scoring.closed_repository import calculate_closed_profile
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.priority import DiagnosticSignal
from backend.app.service.daily_plan import SIGNAL_ORDER, DailyPlanService
from backend.app.utils.max_score import get_max_score

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)


async def add_user(db, email):
    user = User(email=email, password_hash="unused-in-test")
    db.add(user)
    await db.flush()
    return user.id


async def add_group(
    db,
    task_type="grammar_20_28",
    numbers=(20,),
    audio=False,
    slots=1,
    duration_seconds=None,
):
    task = Task(exam_part="written", task_type=task_type, instruction="Practice")
    db.add(task)
    await db.flush()
    if audio:
        db.add(
            TaskMaterial(
                task_id=task.id,
                material_type="audio",
                file_path="media/listening/test.mp3",
                duration_seconds=duration_seconds,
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
            db_session, "listening_1_4", (1, 2, 3, 4), audio=True, duration_seconds=435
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
    assert errors.error_positions == (1,)
    assert errors.minutes == 3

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
    assert errors.error_positions == (1,)
    assert errors.minutes == 3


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

    after_break = await build(db_session, user_id, 15, NOW + timedelta(days=45))
    assert after_break.steps[-1].kind == "review"
    assert after_break.steps[-1].groups[0].task_id == new_grammar


async def test_mastered_material_can_be_due_even_after_recent_practice(db_session):
    user_id = await add_user(db_session, "planner-spaced-review@example.com")
    solved = []
    for day in (30, 28, 26, 24, 21, 19, 17, 15, 13, 11, 9, 8, 1):
        task, entries = await add_group(db_session, numbers=(20, 21))
        solved.append(task)
        for entry in entries:
            await add_answer(db_session, user_id, entry, "yes", NOW - timedelta(days=day))
    reading, _ = await add_group(db_session, "reading_13_19", (13, 14))
    await db_session.commit()
    plan = await build(db_session, user_id, 15)
    practice, review = plan.steps
    assert practice.kind == "practice" and practice.groups[0].task_id == reading
    assert review.kind == "review" and review.groups[0].task_id == solved[0]


async def test_planner_covers_every_scoring_signal():
    assert set(SIGNAL_ORDER) == set(DiagnosticSignal)


@pytest.mark.parametrize(
    "previous,recent,expected",
    [
        ((), (0,), "collect_evidence"),
        ((), (0,) * 3, "improve_skill"),
        ((), (0, 1, 1, 1, 1, 1) * 4, "consolidate_skill"),
        ((0,) * 24, (), "refresh_evidence"),
        ((1,) * 24, (0,), "validate_skill"),
        ((1,) * 24, (0,) * 6, "recover_skill"),
        ((0,) * 24, (1,) * 6, "verify_progress"),
        ((), (1,) * 24, "maintain"),
    ],
)
async def test_daily_practice_and_lesson_accept_real_signals(
    db_session, tmp_path, previous, recent, expected
):
    user_id = await add_user(db_session, "signal@example.com")
    for age, results in ((22, previous), (0, recent)):
        for i, correct in enumerate(results):
            _, (entry,) = await add_group(db_session)
            await add_answer(
                db_session,
                user_id,
                entry,
                "yes" if correct else "wrong",
                NOW - timedelta(days=age + i // 3),
            )
    fresh, entries = await add_group(db_session, numbers=tuple(range(20, 29)))
    await db_session.commit()

    profile = await calculate_closed_profile(db_session, user_id, as_of=NOW)
    assert profile.by_skill["grammar_20_28"].signal == expected
    catalog = publish_catalog(tmp_path, [lesson("grammar_20_28", "forms")])
    planner = DailyPlanService(db_session, theory_catalog_path=catalog)
    plan = await planner.preview(
        user_id, minutes=15, as_of=NOW, review_after=timedelta(days=7)
    )
    assert plan.estimated_minutes <= 15
    theory, practice = plan.steps[:2]
    assert theory.kind == "theory" and theory.lesson.id == "grammar_20_28.forms"
    assert practice.kind == "practice"
    (group,) = practice.groups
    assert group.task_id == fresh
    assert group.exam_task_ids == tuple(exam.id for exam, _ in entries)


async def test_stale_errors_do_not_become_mastery_review(db_session):
    user_id = await add_user(db_session, "stale-errors@example.com")
    for i in range(6):
        _, (entry,) = await add_group(db_session)
        await add_answer(
            db_session, user_id, entry, "wrong", NOW - timedelta(days=30 + i)
        )
    await add_group(db_session)
    await add_group(db_session, "reading_13_19", (13, 14))
    await db_session.commit()

    profile = await calculate_closed_profile(db_session, user_id, as_of=NOW)
    skill = profile.by_skill["grammar_20_28"]
    assert skill.signal == DiagnosticSignal.REFRESH_EVIDENCE
    assert skill.assessment_signal == DiagnosticSignal.IMPROVE_SKILL
    plan = await build(db_session, user_id, 15)
    assert "review" not in {step.kind for step in plan.steps}


async def test_recording_duration_sets_lower_bound_for_group_and_skips_over_budget(
    db_session,
):
    user_id = await add_user(db_session, "planner-duration@example.com")
    measured, _ = await add_group(
        db_session, "listening_5", (5,), audio=True, slots=5, duration_seconds=601
    )
    fallback, _ = await add_group(db_session, "listening_5", (5,), audio=True, slots=5)
    too_long, _ = await add_group(
        db_session, "listening_5", (5,), audio=True, slots=5, duration_seconds=960
    )
    await db_session.commit()

    short = await build(db_session, user_id, 15)
    assert short.steps[0].groups[0].task_id == measured
    assert short.estimated_minutes == 11
    longer = await build(db_session, user_id, 60)
    assert {group.task_id: group.minutes for group in longer.steps[0].groups} == {
        measured: 11,
        fallback: 10,
        too_long: 17,
    }


async def test_overdue_format_overtakes_frequently_practiced_weak_format(db_session):
    user_id = await add_user(db_session, "planner-coverage@example.com")
    for _ in range(5):
        _, (entry,) = await add_group(db_session)
        await add_answer(db_session, user_id, entry, "wrong", NOW - timedelta(hours=5))
    fresh_grammar, _ = await add_group(db_session)
    _, listening_entries = await add_group(
        db_session, "listening_1_4", (1, 2, 3, 4), audio=True
    )
    await add_answer(
        db_session, user_id, listening_entries[0], "yes", NOW - timedelta(days=20)
    )
    fresh_listening, _ = await add_group(
        db_session, "listening_1_4", (1, 2, 3, 4), audio=True
    )
    await db_session.commit()

    preview = await build(db_session, user_id, 15)
    assert preview.steps[0].groups[0].task_id == fresh_listening
    assert fresh_grammar in {group.task_id for group in preview.steps[0].groups}


async def test_empty_bank_and_invalid_budget(db_session):
    user_id = await add_user(db_session, "planner-empty@example.com")
    await db_session.commit()

    preview = await build(db_session, user_id, 15)
    assert preview.steps == ()
    assert preview.estimated_minutes == 0
    with pytest.raises(ValueError, match="15, 30 or 60"):
        await build(db_session, user_id, 10)


def lesson(task_type, topic, position=1, minutes=3):
    return {
        "id": f"{task_type}.{topic}",
        "task_type": task_type,
        "position": position,
        "title": "Правило или стратегия",
        "estimated_minutes": minutes,
        "content_markdown": "Короткое объяснение и новый пример.",
    }


def publish_catalog(tmp_path, lessons):
    path = tmp_path / "theory_lessons.json"
    path.write_text(json.dumps(lessons, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("budget", [15, 30, 60])
async def test_daily_preview_includes_one_lesson_within_daily_budget(
    db_session, tmp_path, budget
):
    user_id = await add_user(db_session, "planner-theory-budget@example.com")
    task_id, _ = await add_group(db_session)
    await db_session.commit()
    entry = lesson("grammar_20_28", "past_simple", minutes=budget // 5)
    catalog = publish_catalog(tmp_path, [entry, lesson("reading_12", "headings")])

    preview = await DailyPlanService(db_session, theory_catalog_path=catalog).preview(
        user_id, minutes=budget, as_of=NOW, review_after=timedelta(days=7)
    )
    theory, practice = preview.steps
    assert theory.kind == "theory" and theory.minutes == budget // 5
    assert theory.lesson.model_dump() == entry
    assert practice.kind == "practice" and practice.groups[0].task_id == task_id
    assert preview.estimated_minutes <= budget


async def test_theory_rotates_across_all_formats_before_advancing_within_one(
    db_session, tmp_path
):
    user_id = await add_user(db_session, "planner-theory-progress@example.com")
    await add_group(db_session)
    await db_session.commit()
    first_lessons = [lesson(task_type, "first") for task_type in TASK_SPECS]
    next_lesson = lesson("grammar_20_28", "second", position=2)
    catalog = publish_catalog(tmp_path, [next_lesson, *reversed(first_lessons)])
    service = DailyPlanService(db_session, theory_catalog_path=catalog)
    completed = set()

    async def preview():
        return await service.preview(
            user_id,
            minutes=15,
            as_of=NOW,
            review_after=timedelta(days=7),
            completed_lesson_ids=completed,
        )

    assert (await preview()).steps[0].lesson.id == "grammar_20_28.first"
    for _ in first_lessons:
        plan = await preview()
        assert plan.steps[0].kind == "theory"
        completed.add(plan.steps[0].lesson.id)
    assert completed == {entry["id"] for entry in first_lessons}
    assert (await preview()).steps[0].lesson.id == next_lesson["id"]
    completed.add(next_lesson["id"])
    assert [step.kind for step in (await preview()).steps] == ["practice"]


async def test_first_lesson_is_deferred_if_it_exceeds_the_theory_budget(
    db_session, tmp_path
):
    user_id = await add_user(db_session, "planner-theory-order@example.com")
    await add_group(db_session)
    await db_session.commit()
    catalog = publish_catalog(
        tmp_path,
        [
            lesson("grammar_20_28", "first", minutes=4),
            lesson("grammar_20_28", "later", position=2, minutes=2),
        ],
    )
    planner = DailyPlanService(db_session, theory_catalog_path=catalog)

    short = await planner.preview(
        user_id, minutes=15, as_of=NOW, review_after=timedelta(days=7)
    )
    assert [step.kind for step in short.steps] == ["practice"]
    longer = await planner.preview(
        user_id, minutes=30, as_of=NOW, review_after=timedelta(days=7)
    )
    assert longer.steps[0].lesson.id == "grammar_20_28.first"


async def test_theory_does_not_displace_a_whole_practice_group(db_session, tmp_path):
    user_id = await add_user(db_session, "planner-theory-audio@example.com")
    task_id, _ = await add_group(
        db_session, "listening_1_4", (1, 2, 3, 4), audio=True, duration_seconds=850
    )
    await db_session.commit()
    catalog = publish_catalog(tmp_path, [lesson("listening_1_4", "alternatives")])

    preview = await DailyPlanService(db_session, theory_catalog_path=catalog).preview(
        user_id, minutes=15, as_of=NOW, review_after=timedelta(days=7)
    )
    (practice,) = preview.steps
    assert practice.kind == "practice"
    assert practice.groups[0].task_id == task_id and practice.minutes == 15


@pytest.mark.parametrize(
    "duplicate, expected",
    [
        ("past_simple", "Duplicate theory lesson ID"),
        ("present_perfect", "Duplicate lesson position"),
    ],
)
async def test_theory_catalog_rejects_duplicate_ids_and_positions(
    tmp_path, duplicate, expected
):
    catalog = publish_catalog(
        tmp_path,
        [
            lesson("grammar_20_28", "past_simple"),
            lesson("grammar_20_28", duplicate),
        ],
    )
    with pytest.raises(ValueError, match=expected):
        load_theory_lessons(catalog)


async def test_compares_short_plans_and_pairs_theory_with_matching_practice(
    db_session, tmp_path
):
    user_id = await add_user(db_session, "planner-paired@example.com")
    _, _ = await add_group(db_session, "reading_13_19", tuple(range(13, 20)))
    matching, _ = await add_group(db_session, "reading_12", (12,), slots=6)
    other, _ = await add_group(db_session, "word_formation_29_34", tuple(range(29, 35)))
    await db_session.commit()
    catalog = publish_catalog(tmp_path, [lesson("reading_12", "match_questions")])
    preview = await DailyPlanService(db_session, theory_catalog_path=catalog).preview(
        user_id,
        minutes=15,
        as_of=NOW,
        review_after=timedelta(days=7),
    )
    theory, practice = preview.steps
    assert theory.lesson.task_type == "reading_12"
    assert {group.task_id for group in practice.groups} == {matching, other}
    assert preview.estimated_minutes == 15


async def test_familiar_groups_do_not_fill_remaining_time(db_session):
    user_id = await add_user(db_session, "planner-no-padding@example.com")
    earlier, (earlier_task,) = await add_group(db_session)
    recent, (recent_task,) = await add_group(db_session)
    fresh, _ = await add_group(db_session)
    await add_answer(db_session, user_id, earlier_task, "yes", NOW - timedelta(days=2))
    await add_answer(db_session, user_id, recent_task, "yes", NOW - timedelta(days=1))
    await db_session.commit()

    preview = await build(db_session, user_id, 60)
    assert [group.task_id for group in preview.steps[0].groups] == [fresh]

    answerable = await db_session.scalar(
        select(TaskItem).where(TaskItem.task_id == fresh)
    )
    exam = await db_session.get(ExamTask, answerable.exam_task_id)
    await add_answer(db_session, user_id, (exam, answerable), "yes", NOW)
    await db_session.commit()
    fallback = await build(db_session, user_id, 60)
    assert [group.task_id for group in fallback.steps[0].groups] == [earlier]
    assert fallback.steps[0].groups[0].task_id != recent


async def test_error_followup_prefers_a_new_group_in_the_reviewed_format(db_session):
    user_id = await add_user(db_session, "planner-followup@example.com")
    _, grammar = await add_group(db_session, numbers=tuple(range(20, 29)))
    _, reading = await add_group(db_session, "reading_13_19", tuple(range(13, 20)))
    fresh_grammar, _ = await add_group(db_session, numbers=tuple(range(20, 29)))
    fresh_reading, fresh_reading_entries = await add_group(
        db_session, "reading_13_19", tuple(range(13, 20))
    )
    await add_answer(db_session, user_id, grammar[0], "yes", NOW - timedelta(days=1))
    wrong = await add_answer(
        db_session, user_id, reading[0], "wrong", NOW - timedelta(days=1)
    )
    await db_session.commit()
    planner = DailyPlanService(db_session)
    kwargs = {
        "minutes": 15,
        "review_after": timedelta(days=7),
        "reviewed_errors": {(wrong, 1)},
        "error_followups": {"reading_13_19": NOW - timedelta(hours=1)},
    }

    next_plan = await planner.preview(user_id, as_of=NOW, **kwargs)
    assert [step.kind for step in next_plan.steps] == ["practice"]
    assert next_plan.steps[0].groups[0].task_id == fresh_reading

    await add_answer(db_session, user_id, fresh_reading_entries[0], "yes", NOW)
    await db_session.commit()
    after_answer = await planner.preview(
        user_id, as_of=NOW + timedelta(minutes=1), **kwargs
    )
    assert after_answer.steps[0].groups[0].task_id == fresh_grammar
