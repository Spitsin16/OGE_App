from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import event

from backend.app.models.daily_plan import DailyPlan, DailyPlanStep, DailyPlanTask
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task import TaskContentSource
from backend.app.models.task_attempt import (
    AttemptMode,
    ExamTaskResult,
    LetterEvaluation,
    TaskAttempt,
    TaskItemAnswer,
)
from backend.app.models.training import Training, TrainingItem, TrainingSelectionMode
from backend.app.planning import TaskGroup
from backend.app.service.practice_time import load_practice_times, personalize_minutes
from backend.tests.test_daily_plan import add_group, add_user
from backend.tests.test_letter_check import make_letter
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_speech_reading import make_reading

pytestmark = pytest.mark.anyio
NOW = datetime(2026, 12, 27, 21, 1, tzinfo=UTC)
WORDS = "word_formation_29_34"
NUMBERS = tuple(range(29, 35))


def test_time_estimate_is_robust_and_changes_gradually():
    group = TaskGroup(1, WORDS, NUMBERS, "full", 6)
    partial = TaskGroup(2, WORDS, (29,), "single", 1)

    def minutes(*observations):
        full, single = personalize_minutes([group, partial], {WORDS: observations})
        assert single == partial
        assert full.exam_task_ids == NUMBERS
        return full.minutes

    assert minutes() == minutes(1, 10800) == 6
    assert 6 < minutes(720) < minutes(720, 720, 720) == 9
    assert minutes(240, 240, 1400) == 5
    assert minutes(*([720] * 10 + [90] * 9)) == 4
    assert group.minutes == 6


def test_audio_duration_is_a_hard_lower_bound():
    group = TaskGroup(1, "listening_5", (5,), "long", 10, minimum_minutes=9)
    (adjusted,) = personalize_minutes([group], {"listening_5": (300,) * 9})
    assert adjusted.minutes == 9


async def result_row(db, uid, task, exam, seconds, maximum, *, at=NOW, **context):
    attempt = TaskAttempt(
        user_id=uid,
        task_id=task,
        active_seconds=seconds,
        created_at=at,
        mode=context.pop("mode", AttemptMode.free_practice),
        **context,
    )
    db.add(attempt)
    await db.flush()
    result = ExamTaskResult(
        attempt_id=attempt.id, exam_task_id=exam, score=0, max_score=maximum
    )
    db.add(result)
    await db.flush()
    return result


async def timed_words(db, uid, entries, seconds=60, *, at=NOW, **context):
    for exam, item in entries:
        result = await result_row(
            db, uid, exam.task_id, exam.id, seconds, 1, at=at, **context
        )
        db.add(
            TaskItemAnswer(
                exam_task_result_id=result.id,
                task_item_id=item.id,
                answer="wrong",
                is_correct=False,
            )
        )


async def test_one_bounded_read_counts_distinct_complete_sets_in_a_study_day(
    db_session,
):
    db = db_session
    uid = await add_user(db, "times@example.com")
    other = await add_user(db, "times-other@example.com")
    for duration in (70, 30):
        task, entries = await add_group(db, WORDS, NUMBERS)
        db.add(
            TaskContentSource(
                task_id=task,
                source="test",
                external_id=str(task),
                content_sha256="b" * 64,
                review_data={},
            )
        )
        await timed_words(db, uid, entries, duration)
        await timed_words(db, uid, entries, 20)
    _, split = await add_group(db, WORDS, NUMBERS)
    # Midnight on the study calendar falls at 21:00 UTC.
    await timed_words(db, uid, split[:3], at=NOW - timedelta(minutes=2))
    await timed_words(db, uid, split[3:])
    _, missing = await add_group(db, WORDS, NUMBERS)
    await timed_words(db, uid, missing[:-1])
    await timed_words(db, uid, missing[-1:], None)
    await timed_words(db, other, missing, 45)
    await db.commit()
    connection = (await db.connection()).sync_connection
    queries = []

    def capture(conn, cursor, statement, params, context, many):
        queries.append(statement)

    event.listen(connection, "before_cursor_execute", capture)
    try:
        assert await load_practice_times(db, uid, as_of=NOW) == {WORDS: (420,)}
    finally:
        event.remove(connection, "before_cursor_execute", capture)
    assert len(queries) == 1 and "LIMIT" in queries[0]
    assert await load_practice_times(db, other, as_of=NOW) == {WORDS: (270,)}


@pytest.mark.parametrize("mode", [AttemptMode.training, AttemptMode.daily])
async def test_partial_sets_never_merge_across_sessions(db_session, mode):
    db = db_session
    uid = await add_user(db, "split@example.com")
    _, split = await add_group(db, WORDS, NUMBERS)
    _, complete = await add_group(db, WORDS, NUMBERS)
    for index, entries in enumerate((split[:3], split[3:], complete)):
        if mode == AttemptMode.training:
            parent = Training(user_id=uid, selection_mode=TrainingSelectionMode.manual)
        else:
            plan = DailyPlan(
                user_id=uid,
                study_date=NOW.date() - timedelta(days=2 - index),
                budget_minutes=15,
                started_at=NOW - timedelta(days=2 - index),
            )
            db.add(plan)
            await db.flush()
            parent = DailyPlanStep(
                daily_plan_id=plan.id, position=1, kind="practice", minutes=6
            )
        db.add(parent)
        await db.flush()
        for position, entry in enumerate(entries, 1):
            fields = {"exam_task_id": entry[0].id, "position": position}
            if mode == AttemptMode.training:
                item = TrainingItem(training_id=parent.id, **fields)
                field = "training_item_id"
            else:
                item = DailyPlanTask(step_id=parent.id, **fields)
                field = "daily_plan_task_id"
            db.add(item)
            await db.flush()
            await timed_words(db, uid, [entry], 75, mode=mode, **{field: item.id})
    await db.commit()
    assert await load_practice_times(db, uid, as_of=NOW) == {WORDS: (450,)}


async def test_matching_requires_all_answers_and_recent_graded_measurements(db_session):
    db = db_session
    uid = await add_user(db, "matching@example.com")
    for state in ("partial", "future", "old", "ungraded", "bad_max", "complete"):
        task, entries = await add_group(db, "reading_12", (12,), slots=6)
        age = {"future": -1, "old": 91}.get(state, 1)
        result = await result_row(
            db, uid, task, entries[0][0].id, 300, 6, at=NOW - timedelta(days=age)
        )
        if state == "ungraded":
            result.score = None
        if state == "bad_max":
            result.max_score = 5
        for index, (_, item) in enumerate(entries):
            blank = state == "partial" and index == 0
            db.add(
                TaskItemAnswer(
                    exam_task_result_id=result.id,
                    task_item_id=item.id,
                    answer="  " if blank else "wrong",
                    is_correct=None if blank else False,
                )
            )
    await db.commit()
    assert await load_practice_times(db, uid, as_of=NOW) == {"reading_12": (300,)}


async def test_ai_checks_use_complete_submissions_and_their_result_time(db_session):
    db = db_session
    uid = await add_user(db, "speaking@example.com")
    task, exam, item = await make_letter(db)
    result = await result_row(db, uid, task.id, exam.id, 1200, 10)
    db.add(
        TaskItemAnswer(
            exam_task_result_id=result.id, task_item_id=item.id, answer="word " * 95
        )
    )
    db.add(
        LetterEvaluation(
            exam_task_result_id=result.id,
            scoring_basis="rubric",
            k1=0,
            k2=0,
            k3=0,
            k4=0,
            feedback=[],
        )
    )
    task, exam = await make_reading(db)
    result = await result_row(db, uid, task, exam, 140, 2)
    result.score = 2
    db.add(
        SpeechRecognitionJob(
            user_id=uid,
            task_id=task,
            exam_task_id=exam,
            exam_task_result_id=result.id,
            scoring_finished_at=NOW,
            operation_id="reading",
            status="completed",
            reference_text="Read aloud",
            transcript="Read aloud",
        )
    )
    for number, ids, delay in (
        (2, ["a", "b", "c", "d", "e", None], 0),
        (2, list("abcdef"), 0),
        (3, ["first"], 1),
        (3, ["second"], 0),
    ):
        task, exam = await make_task(db, number)
        result = await result_row(db, uid, task, exam, 180, 6 if number == 2 else 7)
        db.add(
            OralAssessment(
                user_id=uid,
                task_id=task,
                exam_task_id=exam,
                exam_task_result_id=result.id,
                scoring_finished_at=NOW + timedelta(seconds=delay),
                status="completed",
                exam_number=number,
                task_text="Answer",
                operation_ids=ids,
            )
        )
    await db.commit()
    assert await load_practice_times(db, uid, as_of=NOW) == {
        "writing_35": (1200,),
        "speaking_1": (140,),
        "speaking_2": (180,),
        "speaking_3": (180,),
    }
