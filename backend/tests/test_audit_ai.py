import json
from datetime import UTC, datetime, timedelta
import pytest
from sqlalchemy import select
from backend.app.models.audit import Audit, AuditAiCheck, AuditItem
from backend.app.models.task_attempt import TaskAttempt
from backend.tests.test_training import create_training, headers, register
from backend.tests.test_letter_check import make_letter
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_oral_assessment import make_task

pytestmark = pytest.mark.anyio


async def audit_for(db, user, exam_id, part, number):
    now = datetime.now(UTC)
    audit = Audit(
        user_id=user["user"]["id"],
        set_number=1,
        status="in_progress",
        started_at=now,
        ends_at=now + timedelta(days=3),
    )
    db.add(audit)
    await db.flush()
    item = AuditItem(
        audit_id=audit.id,
        exam_part=part,
        exam_number=number,
        suggested_exam_task_id=exam_id,
    )
    db.add(item)
    await db.commit()
    return item


async def test_letter_counts_towards_audit(client, db_session, monkeypatch):
    user = await register(client, "audit-letter@example.com")
    task, exam, _ = await make_letter(db_session)
    task_id, exam_id = task.id, exam.id
    item = await audit_for(db_session, user, exam_id, "written", 35)

    async def fake(*args):
        return json.dumps({"k1": 3, "k2": 2, "k3": 2, "k4": 2, "feedback": []})

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fake)
    resp = await client.post(
        "/ai/letters/check",
        headers=headers(user),
        json={
            "task_id": task_id,
            "exam_task_id": exam_id,
            "letter_text": " ".join(["word"] * 95),
        },
    )
    assert resp.status_code == 200, resp.text
    await db_session.refresh(item)
    assert item.attempt_id == resp.json()["attempt_id"]


@pytest.mark.parametrize("in_training", [False, True])
async def test_blank_letter_does_not_consume_audit_check(client, db_session, monkeypatch, in_training):
    user = await register(client, "audit-blank-letter@example.com")
    task, exam, _ = await make_letter(db_session)
    item = await audit_for(db_session, user, exam.id, "written", 35)
    payload = {"task_id": task.id, "exam_task_id": exam.id}
    if in_training:
        training = await create_training(client, user, [exam.id])
        assert training.status_code == 200, training.text
        payload["training_item_id"] = training.json()["items"][0]["id"]

    calls = 0

    async def check(*args):
        nonlocal calls
        calls += 1
        return json.dumps({"k1": 3, "k2": 2, "k3": 2, "k4": 2, "feedback": []})

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", check)
    for empty_text in ("", " \t\n ", "...?!"):
        response = await client.post(
            "/ai/letters/check", headers=headers(user), json={**payload, "letter_text": empty_text}
        )
        assert response.status_code == 400, response.text

    await db_session.refresh(item)
    assert item.attempt_id is None
    assert await db_session.scalar(select(AuditAiCheck.id)) is None
    assert await db_session.scalar(select(TaskAttempt.id)) is None
    assert calls == 0

    response = await client.post(
        "/ai/letters/check",
        headers=headers(user),
        json={**payload, "letter_text": " ".join(["word"] * 95)},
    )
    assert response.status_code == 200, response.text
    await db_session.refresh(item)
    assert item.attempt_id == response.json()["attempt_id"]
    assert calls == 1


async def test_reading_counts_towards_audit(client, db_session, monkeypatch):
    user = await register(client, "audit-reading@example.com")
    task, exam = await make_reading(db_session)
    item = await audit_for(db_session, user, exam, "oral", 1)
    _, letter, _ = await make_letter(db_session)
    db_session.add(
        AuditItem(
            audit_id=item.audit_id,
            exam_part="written",
            exam_number=35,
            suggested_exam_task_id=letter.id,
        )
    )
    await db_session.commit()

    async def start(*args, **kwargs):
        return "audit-reading-op"

    async def recognize(*args):
        return "completed", "I like blue skies"

    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.get_recognition", recognize
    )

    async def submit():
        return await client.post(
            "/ai/oral/reading/analyze",
            headers=headers(user),
            data={"task_id": str(task), "exam_task_id": str(exam)},
            files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
        )

    resp = await submit()
    assert resp.status_code == 202, resp.text
    assert (await submit()).status_code == 409
    result = await client.get(
        f"/ai/oral/reading/analyses/{resp.json()['id']}", headers=headers(user)
    )
    assert result.status_code == 200, result.text
    await db_session.refresh(item)
    assert item.attempt_id is not None
    assert (await submit()).status_code == 409


@pytest.mark.parametrize("number", [2, 3])
async def test_oral_counts_towards_audit(client, db_session, monkeypatch, number):
    user = await register(client, f"audit-oral-{number}@example.com")
    task, exam = await make_task(db_session, number)
    item = await audit_for(db_session, user, exam, "oral", number)
    _, letter, _ = await make_letter(db_session)
    db_session.add(
        AuditItem(
            audit_id=item.audit_id,
            exam_part="written",
            exam_number=35,
            suggested_exam_task_id=letter.id,
        )
    )
    await db_session.commit()

    async def start(*args, **kwargs):
        return f"audit-oral-{number}"

    async def recognize(*args):
        return "completed", "I like my school."

    async def assess(*args):
        if number == 2:
            return json.dumps(
                {
                    "questions": [
                        {
                            "question": f"Question {i}?",
                            "score": 1,
                            "explanation": "Good",
                        }
                        for i in range(1, 7)
                    ]
                }
            )
        return json.dumps(
            {
                "k1": 0,
                "k1_explanation": "No",
                "introduction": "I like my school",
                "conclusion": "I like my school",
                "logic_errors": [],
                "language_errors": [],
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)

    async def submit():
        return await client.post(
            "/ai/oral/assessments",
            headers=headers(user),
            data={"task_id": str(task), "exam_task_id": str(exam)},
            files={"answer_1": ("a.wav", wav_bytes(), "audio/wav")},
        )

    resp = await submit()
    assert resp.status_code == 202, resp.text
    assert (await submit()).status_code == 409
    result = await client.get(
        f"/ai/oral/assessments/{resp.json()['id']}", headers=headers(user)
    )
    assert result.status_code == 200, result.text
    await db_session.refresh(item)
    assert item.attempt_id is not None
    assert (await submit()).status_code == 409


async def test_audit_letter_quota_releases_on_failure_and_blocks_repeat(
    client, db_session, monkeypatch
):
    import httpx

    user = await register(client, "audit-letter-quota@example.com")
    task, exam, _ = await make_letter(db_session)
    item = await audit_for(db_session, user, exam.id, "written", 35)
    _, reading_exam_id = await make_reading(db_session)
    db_session.add(
        AuditItem(
            audit_id=item.audit_id,
            exam_part="oral",
            exam_number=1,
            suggested_exam_task_id=reading_exam_id,
        )
    )
    await db_session.commit()
    payload = {
        "task_id": task.id,
        "exam_task_id": exam.id,
        "letter_text": " ".join(["word"] * 95),
    }
    calls = 0

    async def check(*args):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ConnectError("unavailable")
        return json.dumps({"k1": 0, "k2": 0, "k3": 0, "k4": 0, "feedback": []})

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", check)
    for expected in (502, 200, 409):
        response = await client.post(
            "/ai/letters/check", headers=headers(user), json=payload
        )
        assert response.status_code == expected, response.text
    assert calls == 2


async def test_abandoned_audit_ai_reservation_can_be_reclaimed(db_session, client):
    from backend.app.models.audit import AuditAiCheck
    from backend.app.service.audit_ai import reserve_audit_ai_check

    user = await register(client, "stale-audit-check@example.com")
    _, exam, _ = await make_letter(db_session)
    await audit_for(db_session, user, exam.id, "written", 35)
    old_id = await reserve_audit_ai_check(db_session, user["user"]["id"], "written", 35)
    check = await db_session.get(AuditAiCheck, old_id)
    check.created_at = datetime.now(UTC) - timedelta(minutes=16)
    await db_session.commit()
    new_id = await reserve_audit_ai_check(db_session, user["user"]["id"], "written", 35)
    assert new_id != old_id
    assert await db_session.get(AuditAiCheck, old_id) is None


async def test_failed_reading_job_releases_audit_slot(client, db_session, monkeypatch):
    from backend.app.models.audit import AuditAiCheck

    user = await register(client, "audit-reading-failure@example.com")
    task, exam = await make_reading(db_session)
    item = await audit_for(db_session, user, exam, "oral", 1)
    operation_ids = iter(("failed-reading", "retried-reading"))

    async def start(_audio):
        return next(operation_ids)

    async def recognize(operation_id):
        if operation_id == "failed-reading":
            return "failed", None
        return "completed", "I like blue skies"

    monkeypatch.setattr("backend.app.service.speech_reading.speechkit.start_recognition", start)
    monkeypatch.setattr("backend.app.service.speech_reading.speechkit.get_recognition", recognize)

    async def submit():
        return await client.post(
            "/ai/oral/reading/analyze",
            headers=headers(user),
            data={"task_id": str(task), "exam_task_id": str(exam)},
            files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
        )

    initial = await submit()
    assert initial.status_code == 202, initial.text
    failed = await client.get(
        f"/ai/oral/reading/analyses/{initial.json()['id']}", headers=headers(user)
    )
    assert failed.status_code == 200 and failed.json()["status"] == "failed"
    await db_session.refresh(item)
    assert item.attempt_id is None
    assert await db_session.scalar(
        select(AuditAiCheck).where(AuditAiCheck.audit_id == item.audit_id)
    ) is None

    retried = await submit()
    assert retried.status_code == 202, retried.text
    completed = await client.get(
        f"/ai/oral/reading/analyses/{retried.json()['id']}", headers=headers(user)
    )
    assert completed.status_code == 200 and completed.json()["status"] == "completed"
    await db_session.refresh(item)
    assert item.attempt_id is not None
