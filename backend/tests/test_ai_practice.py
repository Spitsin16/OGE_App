from unittest.mock import AsyncMock

import pytest
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.task import (
    ExamTask,
    Task,
    TaskContentSource,
    TaskItem,
    TaskMaterial,
)
from backend.app.schemas.access import AiQuotas, CheckQuota
from backend.app.service.ai_practice import load_ai_groups
from backend.app.service.practice import TaskGroup
from backend.tests.test_letter_check import make_letter
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_speech_reading import make_reading

pytestmark = pytest.mark.anyio


def quotas():
    return AiQuotas(
        letter=CheckQuota(limit=1),
        reading=CheckQuota(limit=1),
        interview=CheckQuota(limit=1),
        monologue=CheckQuota(limit=1),
    )


async def test_catalog_matches_scoring_and_does_not_consume_checks(
    db_session, monkeypatch
):
    task, exam, _ = await make_letter(db_session)
    reading, reading_id = await make_reading(db_session)
    interview, interview_id = await make_task(db_session, 2)
    monologue, monologue_id = await make_task(db_session, 3)
    db_session.add(
        TaskContentSource(
            task_id=task.id,
            source="test",
            external_id="letter",
            content_sha256="A" * 64,
            review_data={},
        )
    )
    await db_session.commit()

    async def no_commit():
        pytest.fail("Catalog reads must not commit the caller's transaction")

    monkeypatch.setattr(db_session, "commit", no_commit)
    available = quotas()
    assert await load_ai_groups(db_session, available) == [
        TaskGroup(task.id, "writing_35", (exam.id,), "sha256:" + "a" * 64, 30),
        TaskGroup(reading, "speaking_1", (reading_id,), f"legacy-task:{reading}", 4),
        TaskGroup(
            interview, "speaking_2", (interview_id,), f"legacy-task:{interview}", 6
        ),
        TaskGroup(
            monologue, "speaking_3", (monologue_id,), f"legacy-task:{monologue}", 5
        ),
    ]
    assert available == quotas()
    assert await db_session.scalar(select(AiCheckReservation)) is None


async def test_used_pending_and_disabled_formats_are_excluded(db_session):
    await make_letter(db_session)
    await make_reading(db_session)
    await make_task(db_session, 2)
    await make_task(db_session, 3)
    available = quotas()
    available.letter.used = 1
    available.interview.pending = 1
    available.reading.limit = 0
    groups = await load_ai_groups(db_session, available)
    assert [group.task_type for group in groups] == ["speaking_3"]


async def test_empty_quotas_skip_database():
    db = AsyncMock(spec=AsyncSession)
    available = AiQuotas(
        **{name: CheckQuota(limit=0) for name in AiQuotas.model_fields}
    )
    assert await load_ai_groups(db, available) == []
    db.execute.assert_not_awaited()


@pytest.mark.parametrize("damage", ["missing", "blank", "review", "invalid_metadata"])
async def test_incomplete_or_flagged_interview_excluded(db_session, damage):
    _, exam_id = await make_task(db_session, 2)
    question = await db_session.scalar(
        select(InterviewQuestion).where(
            InterviewQuestion.exam_task_id == exam_id, InterviewQuestion.position == 6
        )
    )
    if damage == "missing":
        await db_session.delete(question)
    elif damage == "blank":
        question.text = " \n\t"
    elif damage == "review":
        question.source_info = {"requires_review": True}
    else:
        question.source_info = ["not a metadata object"]
    await db_session.flush()
    assert await load_ai_groups(db_session, quotas()) == []


@pytest.mark.parametrize(
    "path", [None, "", "media/  ", "media/../private.mp3", "/tmp/file.mp3"]
)
async def test_interview_requires_usable_audio_material(db_session, path):
    task_id, _ = await make_task(db_session, 2)
    await db_session.execute(
        update(TaskMaterial)
        .where(TaskMaterial.task_id == task_id)
        .values(file_path=path)
    )
    assert await load_ai_groups(db_session, quotas()) == []
    await db_session.execute(
        delete(TaskMaterial).where(TaskMaterial.task_id == task_id)
    )
    assert await load_ai_groups(db_session, quotas()) == []


@pytest.mark.parametrize(
    ("durations", "minimum", "estimated"),
    [
        ((None, None), 1, 6),
        ((120, 150), 5, 6),
        ((150, 180), 6, 6),
        ((150, 181), 7, 7),
    ],
)
async def test_interview_counts_only_usable_audio_and_buffers_once(
    db_session, durations, minimum, estimated
):
    task_id, _ = await make_task(db_session, 2)
    await db_session.execute(
        update(TaskMaterial)
        .where(TaskMaterial.task_id == task_id)
        .values(duration_seconds=durations[0])
    )
    db_session.add_all(
        [
            TaskMaterial(
                task_id=task_id,
                material_type="audio",
                file_path="media/speaking/interview/part2.mp3",
                duration_seconds=durations[1],
            ),
            TaskMaterial(
                task_id=task_id,
                material_type="audio",
                file_path="media/../unavailable.mp3",
                duration_seconds=600,
            ),
        ]
    )
    await db_session.flush()
    (group,) = await load_ai_groups(db_session, quotas())
    assert group.task_type == "speaking_2"
    assert (group.minimum_minutes, group.minutes) == (minimum, estimated)


async def test_broken_tasks_do_not_hide_valid_candidates(db_session):
    _, _, letter_item = await make_letter(db_session)
    letter_item.prompt = "  \n"
    _, reading_id = await make_reading(db_session)
    await db_session.execute(
        update(TaskItem)
        .where(TaskItem.exam_task_id == reading_id)
        .values(prompt="Read aloud.\n\n  ")
    )
    task_id, exam_id = await make_task(db_session, 3)
    db_session.add(
        TaskItem(
            task_id=task_id,
            exam_task_id=exam_id,
            exam_number=3,
            position=2,
            prompt="Extra",
        )
    )
    broken, _, _ = await make_letter(db_session)
    db_session.add(
        TaskContentSource(
            task_id=broken.id,
            source="test",
            external_id="bad-hash",
            content_sha256="not-a-digest",
            review_data={},
        )
    )
    _, valid = await make_reading(db_session)
    groups = await load_ai_groups(db_session, quotas())
    assert [group.exam_task_ids for group in groups] == [(valid,)]


async def test_mismatched_bank_metadata_is_not_schedulable(db_session):
    letter, exam, _ = await make_letter(db_session)
    letter.exam_part = "oral"
    _, wrong_item = await make_task(db_session, 3)
    await db_session.execute(
        update(TaskItem)
        .where(TaskItem.exam_task_id == wrong_item)
        .values(exam_task_id=exam.id)
    )
    reading, _ = await make_reading(db_session)
    db_session.add(ExamTask(task_id=reading, exam_number=2))
    interview, _ = await make_task(db_session, 2)
    await db_session.execute(
        update(Task).where(Task.id == interview).values(task_type="speaking_monologue")
    )
    assert await load_ai_groups(db_session, quotas()) == []
