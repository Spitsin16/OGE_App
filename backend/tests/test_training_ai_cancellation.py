import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from backend.app.exceptions.exception_classes import (
    TrainingAlreadyCompletedError,
    TrainingCheckPendingError,
)
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task_attempt import TaskAttempt
from backend.app.models.training import Training
from backend.app.scoring.profile_repository import calculate_knowledge_profile
from backend.app.service.access import AccessService
from backend.app.service.training import TrainingService
from backend.tests.conftest import TestSessionLocal
from backend.tests.test_letter_check import make_letter
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_training import create_training, headers, register

pytestmark = pytest.mark.anyio


async def start_oral_check(client, db, monkeypatch, number):
    await seed_audit_sets(db)
    user = await register(client, f"oral-training-{number}@example.com")
    task_id, exam_id = await (
        make_reading(db) if number == 1 else make_task(db, number)
    )
    training = (await create_training(client, user, [exam_id])).json()

    async def start(_audio):
        return "training-operation"

    monkeypatch.setattr("backend.app.utils.speechkit.start_recognition", start)
    if number == 1:
        path = "/ai/oral/reading/analyze"
        result_base = "/ai/oral/reading/analyses"
        field = "audio"
    else:
        path = result_base = "/ai/oral/assessments"
        field = "answer_1"
    response = await client.post(
        path,
        headers=headers(user),
        data={
            "task_id": str(task_id),
            "exam_task_id": str(exam_id),
            "training_item_id": str(training["items"][0]["id"]),
        },
        files={field: ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    return user, training, f"{result_base}/{response.json()['id']}"


@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize("legacy", [False, True])
async def test_pending_oral_check_blocks_finish_even_without_reservation(
    client, db_session, monkeypatch, number, legacy
):
    user, training, _ = await start_oral_check(client, db_session, monkeypatch, number)
    check = await db_session.scalar(select(AiCheckReservation))
    if legacy:
        # Legacy jobs predate the optional reservation link (ON DELETE SET NULL).
        await db_session.delete(check)
    else:
        # A long-running job is never an abandoned upload.
        check.created_at = datetime.now(UTC) - timedelta(hours=1)
    await db_session.commit()

    finish = await client.post(
        f"/training/finish_training/{training['id']}", headers=headers(user)
    )
    assert finish.status_code == 409, finish.text
    assert (await db_session.get(Training, training["id"])).completed_at is None
    model = SpeechRecognitionJob if number == 1 else OralAssessment
    job = await db_session.scalar(select(model))
    assert job.status == "pending" and job.scoring_finished_at is None
    assert (job.ai_check_id is None) == legacy
    if not legacy:
        assert (
            await db_session.get(AiCheckReservation, job.ai_check_id)
        ).status == "pending"


async def assert_blocked_during_request(user, training, request, entered, release):
    task = asyncio.create_task(request)
    try:
        await asyncio.wait_for(entered.wait(), 5)
        async with TestSessionLocal() as db:
            with pytest.raises(TrainingCheckPendingError):
                await asyncio.wait_for(
                    TrainingService(db).finish_training(
                        training["id"], user["user"]["id"]
                    ),
                    5,
                )
    finally:
        release.set()
        result = await asyncio.wait_for(task, 5)
    return result


async def test_reading_poll_survives_concurrent_finish(client, db_session, monkeypatch):
    user, training, path = await start_oral_check(client, db_session, monkeypatch, 1)
    entered, release = asyncio.Event(), asyncio.Event()

    async def recognize(_operation):
        entered.set()
        await release.wait()
        return "completed", "I like grey skies."

    monkeypatch.setattr("backend.app.utils.speechkit.get_recognition", recognize)
    result = await assert_blocked_during_request(
        user, training, client.get(path, headers=headers(user)), entered, release
    )
    assert result.status_code == 200 and result.json()["status"] == "completed"
    finish = await client.post(
        f"/training/finish_training/{training['id']}", headers=headers(user)
    )
    assert finish.status_code == 200, finish.text
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1
    assert await db_session.scalar(select(AiCheckReservation.status)) == "used"


@pytest.mark.parametrize("retry_upload", [False, True])
async def test_interview_can_be_skipped_only_while_waiting_for_new_recording(
    client, db_session, monkeypatch, retry_upload
):
    user, training, path = await start_oral_check(client, db_session, monkeypatch, 2)
    auth = headers(user)
    before_finish = datetime.now(UTC)

    async def failed(_operation):
        return "failed", None

    monkeypatch.setattr("backend.app.utils.speechkit.get_recognition", failed)
    result = await client.get(path, headers=auth)
    assert result.json()["status"] == "needs_retry", result.text
    if retry_upload:
        entered, release = asyncio.Event(), asyncio.Event()

        async def retry(_audio):
            entered.set()
            await release.wait()
            return "retry-operation"

        monkeypatch.setattr("backend.app.utils.speechkit.start_recognition", retry)
        response = await assert_blocked_during_request(
            user,
            training,
            client.post(
                f"{path}/retry",
                headers=auth,
                files={"answer_1": ("retry.wav", wav_bytes(), "audio/wav")},
            ),
            entered,
            release,
        )
        assert response.status_code == 202 and response.json()["status"] == "pending"
        result = await client.get(path, headers=auth)
        assert result.json()["status"] == "needs_retry"

    finish = await client.post(
        f"/training/finish_training/{training['id']}", headers=auth
    )
    assert finish.status_code == 200, finish.text
    result = await client.get(path, headers=auth)
    assert result.json()["status"] == "cancelled" and result.json()["result"] is None
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0
    assert await db_session.scalar(select(func.count(AiCheckReservation.id))) == 0

    uid = user["user"]["id"]
    prior = await calculate_knowledge_profile(db_session, uid, as_of=before_finish)
    current = await calculate_knowledge_profile(
        db_session, uid, as_of=datetime.now(UTC)
    )
    assert dict(prior.by_skill["speaking_2"].exclusions) == {"pending": 1}
    assert dict(current.by_skill["speaking_2"].exclusions) == {"skipped": 1}
    assert current.by_skill["speaking_2"].performance is None

    item = training["items"][0]
    retry = await client.post(
        "/ai/oral/assessments",
        headers=auth,
        data={
            "task_id": str(item["task_id"]),
            "exam_task_id": str(item["exam_task_id"]),
        },
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert retry.status_code == 202, retry.text
    assert await db_session.scalar(select(func.count(AiCheckReservation.id))) == 1


async def test_finish_only_discards_abandoned_reservations_in_its_training(
    client, db_session
):
    await seed_audit_sets(db_session)
    user = await register(client, "stale-reservations@example.com")
    _, letter, _ = await make_letter(db_session)
    _, reading_id = await make_reading(db_session)
    training = (await create_training(client, user, [letter.id])).json()
    other = (await create_training(client, user, [reading_id])).json()
    uid = user["user"]["id"]
    access = AccessService(db_session)
    letter_check = await access.reserve_ai_check(
        uid, "written", 35, training_item_id=training["items"][0]["id"]
    )
    reading_check = await access.reserve_ai_check(
        uid, "oral", 1, training_item_id=other["items"][0]["id"]
    )
    finish_path = f"/training/finish_training/{training['id']}"
    response = await client.post(finish_path, headers=headers(user))
    assert response.status_code == 409
    for reservation_id in (letter_check, reading_check):
        check = await db_session.get(AiCheckReservation, reservation_id)
        check.created_at = datetime.now(UTC) - timedelta(minutes=16)
    await db_session.commit()
    response = await client.post(finish_path, headers=headers(user))
    assert response.status_code == 200, response.text
    assert await db_session.get(AiCheckReservation, letter_check) is None
    assert await db_session.get(AiCheckReservation, reading_check) is not None
    with pytest.raises(TrainingAlreadyCompletedError):
        await access.reserve_ai_check(
            uid, "written", 35, training_item_id=training["items"][0]["id"]
        )


@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize("error", [False, True])
async def test_stalled_training_check_releases_quota_on_unsuccessful_poll(
    client, db_session, monkeypatch, number, error
):
    user, training, path = await start_oral_check(
        client, db_session, monkeypatch, number
    )
    auth = headers(user)
    model = SpeechRecognitionJob if number == 1 else OralAssessment
    job = await db_session.scalar(select(model))
    job.created_at = datetime.now(UTC) - timedelta(hours=25)
    await db_session.commit()

    async def stalled(_operation):
        if error:
            raise ValueError("Malformed recognition result")
        return "pending", None

    monkeypatch.setattr("backend.app.utils.speechkit.get_recognition", stalled)
    response = await client.get(path, headers=auth)
    assert response.status_code == 200 and response.json()["status"] == "failed"
    assert await db_session.scalar(select(AiCheckReservation.id)) is None
    assert await db_session.scalar(select(TaskAttempt.id)) is None
    finish = await client.post(
        f"/training/finish_training/{training['id']}", headers=auth
    )
    assert finish.status_code == 200, finish.text


async def test_late_completed_reading_is_preserved(client, db_session, monkeypatch):
    user, _, path = await start_oral_check(client, db_session, monkeypatch, 1)
    job = await db_session.scalar(select(SpeechRecognitionJob))
    job.created_at = datetime.now(UTC) - timedelta(days=2)
    await db_session.commit()

    async def done(_operation):
        return "completed", "I like blue skies."

    monkeypatch.setattr("backend.app.utils.speechkit.get_recognition", done)
    result = await client.get(path, headers=headers(user))
    assert result.json()["status"] == "completed" and result.json()["score"] == 2
    assert await db_session.scalar(select(AiCheckReservation.status)) == "used"


async def test_retry_gets_a_fresh_waiting_period(client, db_session, monkeypatch):
    user, training, path = await start_oral_check(client, db_session, monkeypatch, 2)
    auth = headers(user)
    job = await db_session.scalar(select(OralAssessment))
    job.created_at = datetime.now(UTC) - timedelta(days=2)
    await db_session.commit()

    async def poll(operation):
        if operation == "second":
            return "pending", None
        return "failed", None

    async def resend(_audio):
        return "second"

    monkeypatch.setattr("backend.app.utils.speechkit.get_recognition", poll)
    monkeypatch.setattr("backend.app.utils.speechkit.start_recognition", resend)
    result = await client.get(path, headers=auth)
    assert result.json()["status"] == "needs_retry"
    resent = await client.post(
        f"{path}/retry",
        headers=auth,
        files={"answer_1": ("retry.wav", wav_bytes(), "audio/wav")},
    )
    assert resent.status_code == 202
    assert (await client.get(path, headers=auth)).json()["status"] == "pending"
    finish = await client.post(
        f"/training/finish_training/{training['id']}", headers=auth
    )
    assert finish.status_code == 409
