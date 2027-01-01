import json
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest

from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.subscription import Subscription
from backend.app.models.task import TaskContentSource
from backend.app.scoring.profile_repository import calculate_knowledge_profile
from backend.app.service.access import AccessService
from backend.app.service.ai_quota import MONTHLY_LIMIT
from backend.app.service.subscription import SubscriptionService
from backend.tests.access_helpers import grant_premium
from backend.tests.test_access import access
from backend.tests.test_adaptive_training import add_words, start
from backend.tests.test_letter_check import make_letter
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio


@pytest.fixture
async def paid_student(client, db_session):
    await seed_audit_sets(db_session)
    user = await register(client, "automatic-ai@example.com")
    period = await grant_premium(db_session, user["user"]["id"])
    return user, period.id


async def finish_and_get_scores(client, user, training_id):
    auth = headers(user)
    finished = await client.post(
        f"/training/finish_training/{training_id}", headers=auth
    )
    assert finished.status_code == 200, finished.text
    result = await client.get(
        f"/training/get_training_result/{training_id}", headers=auth
    )
    assert result.status_code == 200, result.text
    return result.json()


async def test_automatic_selects_each_ai_format_once_without_reserving_checks(
    client, db_session, paid_student
):
    user, _ = paid_student
    formats = {}
    for _ in range(2):
        _, letter, _ = await make_letter(db_session)
        formats[letter.id] = "letter"
        _, reading = await make_reading(db_session)
        formats[reading] = "reading"
        for number, name in ((2, "interview"), (3, "monologue")):
            _, exam_id = await make_task(db_session, number)
            formats[exam_id] = name
    before = (await access(client, user))["ai_checks"]
    response = await start(client, user, 180)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["estimated_minutes"] == 45
    assert sorted(formats[item["exam_task_id"]] for item in body["items"]) == sorted(
        before
    )
    assert (await access(client, user))["ai_checks"] == before


async def test_pending_last_letter_check_only_excludes_letters(
    client, db_session, paid_student
):
    user, period_id = paid_student
    await make_letter(db_session)
    _, monologue = await make_task(db_session, 3)
    db_session.add_all(
        AiCheckReservation(
            subscription_id=period_id,
            exam_part="written",
            exam_number=35,
            status="used",
        )
        for _ in range(MONTHLY_LIMIT - 1)
    )
    await db_session.commit()
    await AccessService(db_session).reserve_ai_check(user["user"]["id"], "written", 35)
    before = (await access(client, user))["ai_checks"]
    assert before["letter"]["remaining"] == 0
    response = await start(client, user, 60)
    assert response.status_code == 200, response.text
    assert [item["exam_task_id"] for item in response.json()["items"]] == [monologue]
    assert (await access(client, user))["ai_checks"] == before


async def test_completed_reading_excludes_same_content_even_without_pronunciation_score(
    client, db_session, paid_student, monkeypatch
):
    user, _ = paid_student
    auth = headers(user)

    async def add_reading(digest):
        task_id, exam_id = await make_reading(db_session)
        db_session.add(
            TaskContentSource(
                task_id=task_id,
                source="test",
                external_id=str(task_id),
                content_sha256=digest,
                review_data={},
            )
        )
        await db_session.commit()
        return exam_id

    original = await add_reading("a" * 64)
    created = await start(client, user, 4)
    assert created.status_code == 200, created.text
    training = created.json()
    (item,) = training["items"]
    assert item["exam_task_id"] == original
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition",
        AsyncMock(return_value="reading-job"),
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition",
        AsyncMock(return_value=("completed", "I like blue skies")),
    )
    sent = await client.post(
        "/ai/oral/reading/analyze",
        headers=auth,
        data={
            "task_id": str(item["task_id"]),
            "exam_task_id": str(original),
            "training_item_id": str(item["id"]),
        },
        files={"audio": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert sent.status_code == 202, sent.text
    pending = await client.post(
        f"/training/finish_training/{training['id']}", headers=auth
    )
    assert pending.status_code == 409, pending.text
    details = await client.get(
        f"/training/get_training_details/{training['id']}", headers=auth
    )
    saved_item = details.json()["items"][0]
    assert saved_item["exam_part"] == "oral"
    assert saved_item["task_type"] == "speaking_read_aloud"
    assert saved_item["oral_check"] == {"id": sent.json()["id"], "status": "pending"}
    result = await client.get(
        f"/ai/oral/reading/analyses/{saved_item['oral_check']['id']}", headers=auth
    )
    assert result.status_code == 200, result.text
    assert result.json()["status"] == "completed"
    scores = await finish_and_get_scores(client, user, training["id"])
    assert (scores["completed_tasks"], scores["total_score"], scores["max_score"]) == (
        1,
        2,
        2,
    )
    profile = await calculate_knowledge_profile(
        db_session, user["user"]["id"], as_of=datetime.now(UTC)
    )
    reading = profile.by_skill["speaking_1"]
    assert reading.performance is None
    assert dict(reading.exclusions) == {"unreliable": 1}

    await add_reading("a" * 64)
    fresh = await add_reading("b" * 64)
    following = await start(client, user, 4)
    assert following.status_code == 200, following.text
    assert following.json()["id"] != training["id"]
    assert [row["exam_task_id"] for row in following.json()["items"]] == [fresh]
    assert (await access(client, user))["ai_checks"]["reading"]["used"] == 1


async def test_automatic_letter_counts_once_in_training_and_quota(
    client, db_session, paid_student, monkeypatch
):
    user, _ = paid_student
    await make_letter(db_session)
    assert (await start(client, user, 29)).status_code == 409
    created = await start(client, user, 30)
    assert created.status_code == 200, created.text
    training = created.json()
    (item,) = training["items"]
    provider = AsyncMock(
        return_value=json.dumps({"k1": 3, "k2": 2, "k3": 2, "k4": 1, "feedback": []})
    )
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", provider)
    payload = {
        "task_id": item["task_id"],
        "exam_task_id": item["exam_task_id"],
        "training_item_id": item["id"],
        "letter_text": " ".join(["word"] * 95),
    }
    for status in (200, 409):
        response = await client.post(
            "/ai/letters/check", headers=headers(user), json=payload
        )
        assert response.status_code == status, response.text
    provider.assert_awaited_once()
    scores = await finish_and_get_scores(client, user, training["id"])
    assert (scores["completed_tasks"], scores["total_score"], scores["max_score"]) == (
        1,
        8,
        10,
    )
    assert (await access(client, user))["ai_checks"]["letter"]["used"] == 1


async def test_paid_check_survives_expiration_without_exposing_other_items(
    client, db_session, paid_student, monkeypatch
):
    user, period_id = paid_student
    auth = headers(user)
    period = await db_session.get(Subscription, period_id)
    payment = period.payment_id
    _, reading = await make_reading(db_session)
    await add_words(db_session)
    await db_session.commit()
    body = (await start(client, user, 10)).json()
    assert len(body["items"]) == 7
    item = next(i for i in body["items"] if i["exam_task_id"] == reading)
    monkeypatch.setattr(
        "backend.app.utils.speechkit.start_recognition", AsyncMock(return_value="job")
    )
    monkeypatch.setattr(
        "backend.app.utils.speechkit.get_recognition",
        AsyncMock(return_value=("completed", "I like blue skies")),
    )
    submitted = await client.post(
        "/ai/oral/reading/analyze",
        headers=auth,
        data={
            "task_id": str(item["task_id"]),
            "exam_task_id": str(reading),
            "training_item_id": str(item["id"]),
        },
        files={"audio": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert submitted.status_code == 202
    await SubscriptionService(db_session).revoke(user["user"]["id"], payment)
    details = await client.get(
        f"/training/get_training_details/{body['id']}", headers=auth
    )
    assert details.status_code == 200 and details.json()["total_tasks"] == 7
    (pending,) = details.json()["items"]
    assert pending["id"] == item["id"]
    job_id = pending["oral_check"]["id"]
    result = await client.get(f"/ai/oral/reading/analyses/{job_id}", headers=auth)
    assert result.json()["transcript"] is None
    assert result.json()["score"] == 2
    scores = await finish_and_get_scores(client, user, body["id"])
    assert scores["completed_tasks"] == 1 and scores["total_score"] == 2
