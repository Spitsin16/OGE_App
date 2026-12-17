import json
from datetime import UTC, datetime, timedelta
import pytest
from backend.app.models.audit import Audit, AuditItem
from backend.tests.test_training import headers, register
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


async def test_reading_counts_towards_audit(client, db_session, monkeypatch):
    user = await register(client, "audit-reading@example.com")
    task, exam = await make_reading(db_session)
    item = await audit_for(db_session, user, exam, "oral", 1)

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
    resp = await client.post(
        "/ai/oral/reading/analyze",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert resp.status_code == 202, resp.text
    result = await client.get(
        f"/ai/oral/reading/analyses/{resp.json()['id']}", headers=headers(user)
    )
    assert result.status_code == 200, result.text
    await db_session.refresh(item)
    assert item.attempt_id is not None


@pytest.mark.parametrize("number", [2, 3])
async def test_oral_counts_towards_audit(client, db_session, monkeypatch, number):
    user = await register(client, f"audit-oral-{number}@example.com")
    task, exam = await make_task(db_session, number)
    item = await audit_for(db_session, user, exam, "oral", number)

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
    resp = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert resp.status_code == 202, resp.text
    result = await client.get(
        f"/ai/oral/assessments/{resp.json()['id']}", headers=headers(user)
    )
    assert result.status_code == 200, result.text
    await db_session.refresh(item)
    assert item.attempt_id is not None
