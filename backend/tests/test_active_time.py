import json
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.speech_recognition import SpeechRecognitionJob
from backend.app.models.task_attempt import TaskAttempt
from backend.tests.access_helpers import grant_premium
from backend.tests.test_letter_check import make_letter
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_task_answers import create_number
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio


@pytest.fixture
async def auth(client, db_session):
    await seed_audit_sets(db_session)
    user = await register(client, "active-time@example.com")
    await grant_premium(db_session, user["user"]["id"])
    return headers(user)


async def assert_db_bounds(db, model):
    for value in (0, 10801):
        with pytest.raises(
            IntegrityError, match=f"ck_{model.__tablename__}_active_seconds"
        ):
            async with db.begin_nested():
                await db.execute(update(model).values(active_seconds=value))


@pytest.mark.parametrize("letter", [False, True])
async def test_json_time_is_optional_strict_and_per_number(
    client, db_session, auth, letter
):
    if letter:
        task, exam, _ = await make_letter(db_session)
        path = "/ai/letters/check"
        # A short submission is scored locally, without a provider call.
        payload = {"letter_text": "Hi Ann!"}
    else:
        task, exam, items = await create_number(
            db_session, 5, [["1"]] * 5, task_type="listening_5"
        )
        path = "/answer_task/answer"
        payload = {
            "answers": [{"task_item_id": item.id, "answer": "1"} for item in items]
        }
    payload.update(task_id=task.id, exam_task_id=exam.id)
    for invalid in (True, False, 0, -1, 10801, 1.0, 2.5, "12", ""):
        response = await client.post(
            path, headers=auth, json={**payload, "active_seconds": invalid}
        )
        assert response.status_code == 422, (invalid, response.text)
    assert await db_session.scalar(select(AiCheckReservation.id)) is None

    for fields in (
        {},
        {"active_seconds": None},
        {"active_seconds": 1},
        {"active_seconds": 10800},
    ):
        response = await client.post(path, headers=auth, json={**payload, **fields})
        assert response.status_code == 200, response.text
        assert response.json()["total_score"] == (0 if letter else 5)
    times = await db_session.scalars(
        select(TaskAttempt.active_seconds).order_by(TaskAttempt.id)
    )
    assert times.all() == [None, None, 1, 10800]
    await assert_db_bounds(db_session, TaskAttempt)


def mock_oral_services(monkeypatch, number):
    start = AsyncMock(side_effect=["first-operation", "retry-operation"])
    monkeypatch.setattr("backend.app.utils.speechkit.start_recognition", start)

    async def recognize(operation_id):
        if number == 2 and operation_id == "first-operation":
            return "completed", ""
        return "completed", "I like blue skies."

    monkeypatch.setattr("backend.app.utils.speechkit.poll_recognition", recognize)
    if number == 2:
        evaluation = {
            "questions": [
                {"question": f"Question {i}?", "score": 1, "explanation": "Complete."}
                for i in range(1, 7)
            ]
        }
    else:
        evaluation = {
            "k1": 0,
            "k1_explanation": "Off topic.",
            "introduction": "",
            "conclusion": "",
            "logic_errors": [],
            "language_errors": [],
        }
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.ask_yandex",
        AsyncMock(return_value=json.dumps(evaluation)),
    )
    return start


@pytest.mark.parametrize("number", [1, 2, 3])
@pytest.mark.parametrize("seconds", [None, 137])
async def test_oral_time_is_copied_from_first_submission_only(
    client, db_session, auth, monkeypatch, number, seconds
):
    start = mock_oral_services(monkeypatch, number)
    if number == 1:
        task, exam = await make_reading(db_session)
        path = "/ai/oral/reading/analyze"
        result_base = "/ai/oral/reading/analyses"
        model, field = SpeechRecognitionJob, "audio"
    else:
        task, exam = await make_task(db_session, number)
        path = result_base = "/ai/oral/assessments"
        model, field = OralAssessment, "answer_1"

    data = {"task_id": str(task), "exam_task_id": str(exam)}
    files = {field: ("answer.wav", wav_bytes(), "audio/wav")}
    if seconds is not None:
        for invalid in ("0", "-1", "10801", "true", "1.0", "1.2", "1e2", "1_2"):
            response = await client.post(
                path,
                headers=auth,
                files=files,
                data={**data, "active_seconds": invalid},
            )
            assert response.status_code == 422, (invalid, response.text)
        start.assert_not_awaited()
        assert await db_session.scalar(select(AiCheckReservation.id)) is None
        data["active_seconds"] = str(seconds)

    sent = await client.post(path, headers=auth, data=data, files=files)
    assert sent.status_code == 202, sent.text
    job_id = sent.json()["id"]
    stored_time = select(model.active_seconds).where(model.id == job_id)
    assert (await db_session.scalars(stored_time)).one() == seconds
    assert await db_session.scalar(select(TaskAttempt.id)) is None

    url = f"{result_base}/{job_id}"
    result = await client.get(url, headers=auth)
    if number == 2:
        assert result.json()["status"] == "needs_retry"
        assert await db_session.scalar(select(TaskAttempt.id)) is None
        retry = await client.post(f"{url}/retry", headers=auth, files=files)
        assert retry.status_code == 202, retry.text
        result = await client.get(url, headers=auth)
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "completed", result.text
    assert (await client.get(url, headers=auth)).status_code == 200
    assert (await db_session.scalars(stored_time)).one() == seconds
    assert (
        await db_session.scalars(select(TaskAttempt.active_seconds))
    ).one() == seconds
    if seconds is not None:
        await assert_db_bounds(db_session, model)
