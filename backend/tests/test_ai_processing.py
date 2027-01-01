import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.exceptions.exception_classes import AiCheckLimitError
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.task_attempt import TaskAttempt
from backend.app.service.access import AccessService
from backend.app.service.oral_assessment import OralAssessmentService
from backend.tests.access_helpers import grant_premium
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize("retry", [False, True])
async def test_workers_share_one_provider_call(client, db_session, monkeypatch, retry):
    await seed_audit_sets(db_session)
    user = await register(client, "concurrent-oral@example.com")
    uid = user["user"]["id"]
    await grant_premium(db_session, uid)
    number = 2 if retry else 3
    task, exam = await make_task(db_session, number)
    check_id = await AccessService(db_session).reserve_ai_check(uid, "oral", number)
    job = OralAssessment(
        user_id=uid,
        task_id=task,
        exam_task_id=exam,
        exam_number=number,
        task_text="Discuss school.",
        operation_ids=["op"] * (6 if retry else 1),
        status="needs_retry" if retry else "pending",
        evaluation={"retry_positions": [1]} if retry else None,
        ai_check_id=check_id,
        processing_started_at=datetime.now(UTC) - timedelta(hours=1),
    )
    db_session.add(job)
    await db_session.commit()
    job_id = job.id
    started, resume = asyncio.Event(), asyncio.Event()
    calls = []

    async def recognize(operation_id):
        return "completed", "I like my school."

    async def provider(*args):
        calls.append("call")
        started.set()
        await asyncio.wait_for(resume.wait(), 5)
        if retry:
            return "new-operation"
        return json.dumps(
            {
                "k1": 0,
                "k1_explanation": "No answer to the topic",
                "introduction": "",
                "conclusion": "",
                "logic_errors": [],
                "language_errors": [],
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", provider
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", provider)
    sessions = async_sessionmaker(
        db_session.bind, expire_on_commit=False, autoflush=False
    )

    async def submit():
        async with sessions() as db:
            service = OralAssessmentService(db)
            if retry:
                return await service.retry_interview(
                    uid, job_id, [wav_bytes()] + [b""] * 5
                )
            return await service.get_result(uid, job_id)

    first = asyncio.create_task(submit())
    try:
        await asyncio.wait_for(started.wait(), 3)
        if retry:
            with pytest.raises(AiCheckLimitError):
                await asyncio.wait_for(submit(), 3)
        else:
            assert (await asyncio.wait_for(submit(), 3)).status == "pending"
    finally:
        resume.set()
        result = await first
    assert calls == ["call"]
    assert result.status == ("pending" if retry else "completed")
    await db_session.refresh(job)
    assert job.processing_started_at is None
    if retry:
        assert job.operation_ids[0] == "new-operation"
    check = await db_session.get(AiCheckReservation, check_id)
    assert check.status == ("pending" if retry else "used")
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == (
        0 if retry else 1
    )


@pytest.mark.parametrize(("number", "status_code"), [(1, 404), (3, 410)])
async def test_transient_error_keeps_slot_then_missing_operation_releases_it(
    client, db_session, monkeypatch, number, status_code
):
    await seed_audit_sets(db_session)
    user = await register(client, "missing-operation@example.com")
    if number == 1:
        task, exam = await make_reading(db_session)
        path, field = "/ai/oral/reading/analyze", "audio"
        base = "/ai/oral/reading/analyses"
    else:
        task, exam = await make_task(db_session, number)
        path, field = "/ai/oral/assessments", "answer_1"
        base = path
    statuses = iter([429, 503, status_code])

    async def start(audio):
        return "missing-operation"

    async def poll(operation_id):
        request = httpx.Request("GET", "https://example.test/operations")
        httpx.Response(next(statuses), request=request).raise_for_status()

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition", poll
    )
    response = await client.post(
        path,
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={field: ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202
    url = f"{base}/{response.json()['id']}"
    assert (await client.get(url, headers=headers(user))).json()["status"] == "pending"
    assert (await client.get(url, headers=headers(user))).status_code == 502
    assert await db_session.scalar(select(AiCheckReservation.status)) == "pending"
    last = await client.get(url, headers=headers(user))
    assert last.json()["status"] == "failed"
    assert await db_session.scalar(select(func.count(AiCheckReservation.id))) == 0
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0
