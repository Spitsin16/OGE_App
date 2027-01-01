import io
import wave
from datetime import UTC, datetime

import httpx
import pytest
from sqlalchemy import func, select

from backend.app.exceptions.exception_classes import InvalidTaskAnswersError
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import TaskAttempt
from backend.app.scoring.profile_repository import calculate_knowledge_profile
from backend.app.utils.reading_analysis import (
    compare_reading,
    estimate_text_match_score,
    validate_reading_audio,
)
from backend.tests.access_helpers import grant_premium
from backend.tests.test_training import create_training, headers, register

pytestmark = pytest.mark.anyio


def wav_bytes(seconds: int = 1, channels: int = 1) -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(b"\0\0" * 8000 * seconds * channels)
    return buffer.getvalue()


async def make_reading(db):
    task = Task(
        exam_part="oral", task_type="speaking_read_aloud", instruction="Read aloud"
    )
    db.add(task)
    await db.flush()
    exam = ExamTask(task_id=task.id, exam_number=1)
    db.add(exam)
    await db.flush()
    item = TaskItem(
        task_id=task.id,
        exam_task_id=exam.id,
        exam_number=1,
        position=1,
        prompt="Task 1. Read the text aloud.\n\nI like blue skies.",
        correct_answers=None,
    )
    db.add(item)
    await db.commit()
    return task.id, exam.id


def test_reading_differences_are_not_pronunciation_scores():
    assert compare_reading("I like blue skies.", "I like blue skies") == []
    assert compare_reading("I like blue skies.", "I like grey skies") == [
        {"kind": "replace", "expected": "blue", "recognized": "grey"},
    ]
    assert compare_reading("I like blue skies.", "I like skies") == [
        {"kind": "delete", "expected": "blue", "recognized": ""},
    ]


def test_spoken_numbers_and_years_match_written_digits():
    reference = "70 percent was recorded in 1875."
    assert (
        compare_reading(
            reference, "seventy percent was recorded in eighteen seventy five"
        )
        == []
    )
    assert (
        compare_reading(
            reference,
            "seventy percent was recorded in one thousand eight hundred seventy five",
        )
        == []
    )
    assert compare_reading(
        reference, "sixty percent was recorded in eighteen seventy five"
    ) == [{"kind": "replace", "expected": "70", "recognized": "sixty"}]


def test_experimental_score_is_based_only_on_text_match():
    assert estimate_text_match_score("I like blue skies", "I like blue skies") == 2
    assert estimate_text_match_score("I like blue skies", "I like grey skies") == 0
    assert estimate_text_match_score("I like blue skies", "") is None
    reference = "one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty"
    one_difference = "wrong " + " ".join(reference.split()[1:])
    two_differences = "wrong wrong " + " ".join(reference.split()[2:])
    assert estimate_text_match_score(reference, one_difference) == 2
    assert estimate_text_match_score(reference, two_differences) == 1


def test_wav_validation_rejects_bad_audio():
    validate_reading_audio(wav_bytes())
    with pytest.raises(InvalidTaskAnswersError):
        validate_reading_audio(b"not a wav")
    with pytest.raises(InvalidTaskAnswersError):
        validate_reading_audio(wav_bytes(channels=2))
    with pytest.raises(InvalidTaskAnswersError):
        validate_reading_audio(wav_bytes(seconds=121))
    with pytest.raises(InvalidTaskAnswersError):
        validate_reading_audio(wav_bytes()[:-10])


async def test_reading_starts_then_returns_saved_preliminary_result(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-reading@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task_id, exam_id = await make_reading(db_session)
    calls = []

    async def start(audio):
        calls.append("start")
        return "operation-123"

    async def get(operation):
        calls.append("get")
        return "completed", "I like grey skies"

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition", get
    )
    response = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(user),
        data={"task_id": str(task_id), "exam_task_id": str(exam_id)},
        files={"audio": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    assert response.json()["status"] == "pending"
    assert "operation-123" not in response.text
    other = await register(client, "oral-other@example.com")
    assert (
        await client.get(f"/ai/oral/reading/analyses/{job_id}", headers=headers(other))
    ).status_code == 404
    result = await client.get(
        f"/ai/oral/reading/analyses/{job_id}", headers=headers(user)
    )
    assert result.status_code == 200
    body = result.json()
    assert body["status"] == "completed" and body["score"] == 2 and not body["is_final"]
    assert body["score_basis"] == "reading"
    assert body["transcript"] == "I like grey skies"
    assert body["differences"] == [
        {"kind": "replace", "expected": "blue", "recognized": "grey"}
    ]
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1
    assert (
        await client.get(f"/ai/oral/reading/analyses/{job_id}", headers=headers(user))
    ).json() == body
    assert calls == ["start", "get"]
    profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    reading = profile.by_skill["speaking_1"]
    assert reading.performance is None and reading.evidence_count == 0
    assert dict(reading.exclusions) == {"unreliable": 1}


async def test_pending_and_failed_recognition(client, db_session, monkeypatch):
    user = await register(client, "oral-pending@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task_id, exam_id = await make_reading(db_session)

    async def start(audio):
        return "pending-operation"

    statuses = iter([("pending", None), ("failed", None)])

    async def get(operation):
        return next(statuses)

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition", get
    )
    response = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(user),
        data={"task_id": str(task_id), "exam_task_id": str(exam_id)},
        files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
    )
    job_id = response.json()["id"]
    assert (
        await client.get(f"/ai/oral/reading/analyses/{job_id}", headers=headers(user))
    ).json()["status"] == "pending"
    failed = await client.get(
        f"/ai/oral/reading/analyses/{job_id}", headers=headers(user)
    )
    assert failed.json()["status"] == "failed" and failed.json()["score"] is None

    profile = await calculate_knowledge_profile(
        db_session, user["user"]["id"], as_of=datetime.now(UTC)
    )
    reading = profile.by_skill["speaking_1"]
    assert reading.performance is None
    assert dict(reading.exclusions) == {"technical_failure": 1}


async def test_invalid_audio_and_provider_errors_are_not_saved(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-errors@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task_id, exam_id = await make_reading(db_session)

    async def fail(audio):
        raise httpx.ConnectError("unavailable")

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", fail
    )
    fields = {"task_id": str(task_id), "exam_task_id": str(exam_id)}
    bad = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(user),
        data=fields,
        files={"audio": ("a.wav", b"invalid", "audio/wav")},
    )
    assert bad.status_code == 400
    failed = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(user),
        data=fields,
        files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert failed.status_code == 502
    assert await db_session.scalar(select(func.count(SpeechRecognitionJob.id))) == 0


async def test_reading_rejects_other_users_training(client, db_session, monkeypatch):
    owner = await register(client, "oral-owner@example.com")
    await grant_premium(db_session, owner["user"]["id"])
    other = await register(client, "oral-stranger@example.com")
    task_id, exam_id = await make_reading(db_session)
    training = (await create_training(client, owner, [exam_id])).json()

    async def fail(audio):
        raise AssertionError("must not call SpeechKit")

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", fail
    )
    response = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(other),
        data={
            "task_id": str(task_id),
            "exam_task_id": str(exam_id),
            "training_item_id": str(training["items"][0]["id"]),
        },
        files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 400
    assert await db_session.scalar(select(func.count(SpeechRecognitionJob.id))) == 0


async def test_training_waits_while_audio_is_sent(client, db_session, monkeypatch):
    import asyncio

    from backend.app.exceptions.exception_classes import TrainingCheckPendingError
    from backend.app.service.speech_reading import SpeechReadingService
    from backend.app.service.training import TrainingService
    from backend.tests.conftest import TestSessionLocal

    user = await register(client, "oral-race@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task_id, exam_id = await make_reading(db_session)
    training = (await create_training(client, user, [exam_id])).json()
    started, release = asyncio.Event(), asyncio.Event()

    async def delayed(audio):
        started.set()
        await release.wait()
        return "operation-race"

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", delayed
    )
    async with TestSessionLocal() as first, TestSessionLocal() as second:
        work = asyncio.create_task(
            SpeechReadingService(first).start(
                user["user"]["id"],
                task_id,
                exam_id,
                wav_bytes(),
                training["items"][0]["id"],
            )
        )
        service = TrainingService(second)
        try:
            await asyncio.wait_for(started.wait(), 5)
            with pytest.raises(TrainingCheckPendingError):
                await asyncio.wait_for(
                    service.finish_training(training["id"], user["user"]["id"]), 5
                )
        finally:
            release.set()
            result = await asyncio.wait_for(work, 5)
        assert result.status == "pending"
    assert await db_session.scalar(select(func.count(SpeechRecognitionJob.id))) == 1


async def test_reading_is_saved_and_counted_in_training(
    client, db_session, monkeypatch
):
    user = await register(client, "reading-training-result@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task_id, exam_id = await make_reading(db_session)
    training = (await create_training(client, user, [exam_id])).json()
    item_id = training["items"][0]["id"]

    async def start(audio):
        return "training-reading-operation"

    async def recognize(operation):
        return "completed", "I like blue skies"

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition", recognize
    )
    response = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(user),
        data={
            "task_id": str(task_id),
            "exam_task_id": str(exam_id),
            "training_item_id": str(item_id),
        },
        files={"audio": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    result_url = f"/ai/oral/reading/analyses/{response.json()['id']}"
    result = await client.get(result_url, headers=headers(user))
    assert result.status_code == 200 and result.json()["score"] == 2
    assert (await client.get(result_url, headers=headers(user))).json() == result.json()
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1
    assert (
        await client.post(
            f"/training/finish_training/{training['id']}", headers=headers(user)
        )
    ).status_code == 200
    summary = await client.get(
        f"/training/get_training_result/{training['id']}", headers=headers(user)
    )
    assert (
        summary.status_code == 200
        and summary.json()["total_score"] == 2
        and summary.json()["max_score"] == 2
    )
