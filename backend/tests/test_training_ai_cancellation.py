import asyncio
from datetime import UTC, datetime

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from backend.app.database import get_db
from backend.app.main import app
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.task_attempt import TaskAttempt
from backend.app.scoring.profile_repository import calculate_knowledge_profile
from backend.tests.conftest import TestSessionLocal
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_training import create_training, headers, register

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("number", [1, 2, 3])
async def test_finishing_training_cancels_oral_assessment_and_releases_audit_slot(
    db_session, monkeypatch, number
):
    await seed_audit_sets(db_session)
    task_id, exam_id = await (
        make_reading(db_session) if number == 1 else make_task(db_session, number)
    )

    async def request_session():
        async with TestSessionLocal() as db:
            yield db

    # Both services use the same provider module.
    operations = iter(("training-operation", "free-operation"))
    provider_poll_started = asyncio.Event()
    release_provider = asyncio.Event()

    async def start(_audio):
        return next(operations)

    async def recognize(_operation):
        if number == 2:
            return "failed", None
        assert number == 1
        provider_poll_started.set()
        await release_provider.wait()
        return "completed", "I like grey skies."

    monkeypatch.setitem(app.dependency_overrides, get_db, request_session)
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition", recognize
    )

    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        user = await register(client, f"cancel-oral-{number}@example.com")
        auth = headers(user)
        training = (await create_training(client, user, [exam_id])).json()
        data = {"task_id": str(task_id), "exam_task_id": str(exam_id)}
        if number == 1:
            submit_path, result_base, field = (
                "/ai/oral/reading/analyze",
                "/ai/oral/reading/analyses",
                "audio",
            )
        else:
            submit_path = result_base = "/ai/oral/assessments"
            field = "answer_1"
        files = {field: ("answer.wav", wav_bytes(), "audio/wav")}
        started = await client.post(
            submit_path,
            headers=auth,
            data={**data, "training_item_id": str(training["items"][0]["id"])},
            files=files,
        )
        assert started.status_code == 202, started.text
        result_path = f"{result_base}/{started.json()['id']}"
        before_finish = datetime.now(UTC)

        if number == 2:
            polled = await client.get(result_path, headers=auth)
            assert polled.json()["status"] == "needs_retry", polled.text

        late_poll = None
        if number == 1:
            late_poll = asyncio.create_task(client.get(result_path, headers=auth))
        try:
            if late_poll is not None:
                await asyncio.wait_for(provider_poll_started.wait(), timeout=5)
            finished = await client.post(
                f"/training/finish_training/{training['id']}", headers=auth
            )
            assert finished.status_code == 200, finished.text
        finally:
            release_provider.set()
            if late_poll is not None:
                late_result = await asyncio.wait_for(late_poll, timeout=5)
        if late_poll is not None:
            assert late_result.json()["status"] == "cancelled", late_result.text

        result = await client.get(result_path, headers=auth)
        assert result.status_code == 200
        assert result.json()["status"] == "cancelled"
        assert (
            result.json().get("score") is None and result.json().get("result") is None
        )
        async with TestSessionLocal() as db:
            assert await db.scalar(select(func.count(TaskAttempt.id))) == 0
            assert await db.scalar(select(func.count(AiCheckReservation.id))) == 0

            uid = user["user"]["id"]
            prior = await calculate_knowledge_profile(db, uid, as_of=before_finish)
            current = await calculate_knowledge_profile(db, uid, as_of=datetime.now(UTC))
            skill = f"speaking_{number}"
            assert dict(prior.by_skill[skill].exclusions) == {"pending": 1}
            assert dict(current.by_skill[skill].exclusions) == {"skipped": 1}
            assert current.by_skill[skill].performance is None

        retry = await client.post(submit_path, headers=auth, data=data, files=files)
        assert retry.status_code == 202, retry.text
        async with TestSessionLocal() as db:
            assert await db.scalar(select(func.count(AiCheckReservation.id))) == 1
