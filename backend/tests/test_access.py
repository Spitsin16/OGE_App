import asyncio
import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from backend.app.exceptions.exception_classes import AiCheckLimitError
from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.audit import Audit
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.task_attempt import TaskAttempt
from backend.app.service.access import AccessService
from backend.app.service.ai_quota import release_ai_check, settle_ai_check
from backend.app.service.subscription import SubscriptionService
from backend.tests.access_helpers import grant_premium
from backend.tests.test_audit_trial import prepare_audit
from backend.tests.test_letter_check import make_letter
from backend.tests.test_oral_assessment import make_task
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_speech_reading import make_reading, wav_bytes
from backend.tests.test_training import create_training, headers, register

pytestmark = pytest.mark.anyio
FORMATS = [
    ("written", 35, "letter"),
    ("oral", 1, "reading"),
    ("oral", 2, "interview"),
    ("oral", 3, "monologue"),
]


async def access(client, user):
    response = await client.get("/access/me", headers=headers(user))
    assert response.status_code == 200, response.text
    return response.json()


async def test_current_user_only_and_no_client_side_upgrade(client, db_session):
    assert (await client.get("/access/me")).status_code == 401
    await seed_audit_sets(db_session)
    user = await register(client, "access@example.com")
    other = await register(client, "other@example.com")
    await grant_premium(db_session, other["user"]["id"])
    query = {"user_id": other["user"]["id"], "mode": "premium"}
    state = (await client.get("/access/me", params=query, headers=headers(user))).json()
    assert state["mode"] == "audit"
    assert state["features"]["ai_tasks"] is True
    assert state["features"]["daily_plan"] is False
    assert set(state["ai_checks"]) == {name for _, _, name in FORMATS}
    for quota in state["ai_checks"].values():
        assert quota == {"limit": 1, "pending": 0, "used": 0, "remaining": 1}
    paid = await access(client, other)
    assert paid["mode"] == "premium"
    assert all(paid["features"].values())
    assert "payment_id" not in str(paid) and "subscription_id" not in str(paid)
    assert (
        await client.post("/access/me", json=query, headers=headers(user))
    ).status_code == 405


@pytest.mark.parametrize(
    ("days", "completed", "mode"), [(3, 21, "audit"), (3, 22, "free"), (5, 0, "free")]
)
async def test_access_advances_trial_lazily(client, db_session, days, completed, mode):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=days, minutes=1), completed=completed
    )
    state = await access(client, user)
    assert state["mode"] == mode
    await db_session.refresh(audit)
    if mode == "free":
        assert state["ends_at"] is None
        assert audit.status == "completed"
        assert not any(state["features"].values())
        assert all(
            q["limit"] == q["remaining"] == 0 for q in state["ai_checks"].values()
        )
    else:
        assert datetime.fromisoformat(state["ends_at"]) == audit.started_at + timedelta(
            days=5
        )
        assert audit.status == "in_progress"


async def test_new_month_has_independent_balance_with_no_carry_over(client, db_session):
    await seed_audit_sets(db_session)
    user = await register(client, "renew@example.com")
    uid = user["user"]["id"]
    service = AccessService(db_session)
    trial_id = await service.reserve_ai_check(uid, "oral", 1)
    first = await grant_premium(db_session, uid)
    second = await grant_premium(db_session, uid)
    await settle_ai_check(db_session, trial_id, succeeded=True)
    await db_session.commit()
    assert (await access(client, user))["ai_checks"]["reading"]["remaining"] == 15
    check_id = await service.reserve_ai_check(uid, "oral", 1)
    state = await access(client, user)
    assert state["ai_checks"]["reading"] == {
        "limit": 15,
        "pending": 1,
        "used": 0,
        "remaining": 14,
    }
    assert datetime.fromisoformat(state["ends_at"]) == first.ends_at
    yesterday = datetime.now(UTC) - timedelta(days=1)
    first.starts_at = yesterday - timedelta(days=31)
    first.ends_at = second.starts_at = yesterday
    await db_session.commit()
    await settle_ai_check(db_session, check_id, succeeded=True)
    await db_session.commit()
    state = await access(client, user)
    assert datetime.fromisoformat(state["ends_at"]) == second.ends_at
    assert all(q["remaining"] == 15 for q in state["ai_checks"].values())
    row = await db_session.get(AiCheckReservation, check_id)
    assert (row.subscription_id, row.status) == (first.id, "used")
    assert (await db_session.get(AiCheckReservation, trial_id)).subscription_id is None


@pytest.mark.parametrize(("part", "number", "name"), FORMATS)
async def test_two_requests_compete_for_last_slot(
    client, db_session, part, number, name
):
    await seed_audit_sets(db_session)
    user = await register(client, "race@example.com")
    uid = user["user"]["id"]
    period = await grant_premium(db_session, uid)
    db_session.add_all(
        AiCheckReservation(
            subscription_id=period.id, exam_part=part, exam_number=number, status="used"
        )
        for _ in range(14)
    )
    await db_session.commit()
    sessions = async_sessionmaker(
        db_session.bind, expire_on_commit=False, autoflush=False
    )

    async def reserve():
        async with sessions() as db:
            return await AccessService(db).reserve_ai_check(uid, part, number)

    results = await asyncio.wait_for(
        asyncio.gather(reserve(), reserve(), return_exceptions=True), 10
    )
    assert sum(isinstance(r, AiCheckLimitError) for r in results) == 1
    [slot] = [r for r in results if isinstance(r, int)]
    state = await access(client, user)
    assert state["ai_checks"][name] == {
        "limit": 15,
        "pending": 1,
        "used": 14,
        "remaining": 0,
    }
    assert all(q["remaining"] == 15 for k, q in state["ai_checks"].items() if k != name)
    await settle_ai_check(db_session, slot, succeeded=True)
    await db_session.commit()
    await release_ai_check(db_session, slot)
    assert (await access(client, user))["ai_checks"][name]["used"] == 15
    with pytest.raises(AiCheckLimitError):
        await AccessService(db_session).reserve_ai_check(uid, part, number)


@pytest.mark.parametrize(("part", "number", "name"), FORMATS)
async def test_free_and_exhausted_period_never_call_provider(
    client, db_session, monkeypatch, part, number, name
):
    user, _, _ = await prepare_audit(
        client, db_session, age=timedelta(days=6), completed=0
    )
    uid = user["user"]["id"]

    async def forbidden(*args, **kwargs):
        pytest.fail("A rejected check reached an external provider")

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", forbidden)
    monkeypatch.setattr(
        "backend.app.service.speech_reading.speechkit.start_recognition", forbidden
    )
    if name == "letter":
        task, exam, _ = await make_letter(db_session)
        path = "/ai/letters/check"
        payload = {
            "json": {
                "task_id": task.id,
                "exam_task_id": exam.id,
                "letter_text": "word " * 95,
            }
        }
    else:
        if number == 1:
            task, exam = await make_reading(db_session)
            path, field = "/ai/oral/reading/analyze", "audio"
        else:
            task, exam = await make_task(db_session, number)
            path, field = "/ai/oral/assessments", "answer_1"
        payload = {
            "data": {"task_id": str(task), "exam_task_id": str(exam)},
            "files": {field: ("a.wav", wav_bytes(), "audio/wav")},
        }
    denied = await client.post(path, headers=headers(user), **payload)
    assert denied.status_code == 403, denied.text
    period = await grant_premium(db_session, uid)
    db_session.add_all(
        AiCheckReservation(
            subscription_id=period.id, exam_part=part, exam_number=number, status="used"
        )
        for _ in range(15)
    )
    await db_session.commit()
    denied = await client.post(path, headers=headers(user), **payload)
    assert denied.status_code == 409, denied.text
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0
    assert await db_session.scalar(select(func.count(AiCheckReservation.id))) == 15


async def test_paid_letter_balance_is_shared_with_training_and_archive_is_redacted(
    client, db_session, monkeypatch
):
    await seed_audit_sets(db_session)
    user = await register(client, "letter@example.com")
    uid = user["user"]["id"]
    period = await grant_premium(db_session, uid)
    task, exam, _ = await make_letter(db_session)

    async def grade(*args):
        return json.dumps({"k1": 3, "k2": 1, "k3": 2, "k4": 1, "feedback": ["private"]})

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", grade)
    data = {"task_id": task.id, "exam_task_id": exam.id, "letter_text": "word " * 95}
    first = await client.post("/ai/letters/check", headers=headers(user), json=data)
    assert first.status_code == 200, first.text
    training = (await create_training(client, user, [exam.id])).json()
    data["training_item_id"] = training["items"][0]["id"]
    second = await client.post("/ai/letters/check", headers=headers(user), json=data)
    assert second.status_code == 200, second.text
    assert (await access(client, user))["ai_checks"]["letter"]["used"] == 2
    path = f"/ai/letters/results/{first.json()['exam_task_result_id']}"
    await SubscriptionService(db_session).revoke(uid, period.payment_id)
    basic = (await client.get(path, headers=headers(user))).json()
    assert basic["total_score"] == 7 and basic["max_score"] == 10
    assert "feedback" not in basic and "k1" not in basic
    assert (await access(client, user))["mode"] == "free"
    await grant_premium(db_session, uid)
    assert (await client.get(path, headers=headers(user))).json()["feedback"] == [
        "private"
    ]


async def test_late_reading_keeps_its_slot_and_basic_score(
    client, db_session, monkeypatch
):
    await seed_audit_sets(db_session)
    user = await register(client, "late@example.com")
    uid = user["user"]["id"]
    period = await grant_premium(db_session, uid)
    original_period_id = period.id
    payment_id = period.payment_id
    task, exam = await make_reading(db_session)
    item = (await create_training(client, user, [exam])).json()["items"][0]["id"]
    calls = []

    async def start(audio):
        calls.append(audio)
        return "late-operation"

    async def recognize(operation):
        return "completed", "private recording"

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
            data={
                "task_id": str(task),
                "exam_task_id": str(exam),
                "training_item_id": str(item),
            },
            files={"audio": ("a.wav", wav_bytes(), "audio/wav")},
        )

    started = await submit()
    assert started.status_code == 202
    path = f"/ai/oral/reading/analyses/{started.json()['id']}"
    check = await db_session.scalar(select(AiCheckReservation))
    check.created_at = datetime.now(UTC) - timedelta(hours=1)
    await db_session.commit()
    # A transport error after the job commit must not release its pending slot.
    await release_ai_check(db_session, check.id)
    assert (await access(client, user))["ai_checks"]["reading"]["pending"] == 1
    assert (await submit()).status_code == 409
    assert len(calls) == 1
    await SubscriptionService(db_session).revoke(uid, payment_id)
    for _ in range(2):
        result = await client.get(path, headers=headers(user))
        assert result.status_code == 200, result.text
        assert result.json()["score"] == 2
        assert result.json()["transcript"] is result.json()["differences"] is None
    await db_session.refresh(check)
    assert check.status == "used" and check.subscription_id == original_period_id
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1


async def test_free_cannot_resubmit_interview_or_read_private_answers(
    client, db_session, monkeypatch
):
    user, _, _ = await prepare_audit(
        client, db_session, age=timedelta(days=6), completed=0
    )
    uid = user["user"]["id"]
    task, exam = await make_task(db_session, 2)
    job = OralAssessment(
        user_id=uid,
        task_id=task,
        exam_task_id=exam,
        exam_number=2,
        task_text="test",
        operation_ids=["op"] * 6,
        status="needs_retry",
        evaluation={"retry_positions": [1], "recognized_answers": {"2": "private"}},
    )
    db_session.add(job)
    await db_session.commit()

    async def forbidden(*args, **kwargs):
        pytest.fail("Free retry reached provider")

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", forbidden
    )
    path = f"/ai/oral/assessments/{job.id}"
    assert (await client.get(path, headers=headers(user))).json()["result"] is None
    retry = await client.post(
        path + "/retry",
        headers=headers(user),
        files={"answer_1": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert retry.status_code == 403
    job.status = "completed"
    job.evaluation = {"score": 4, "max_score": 6, "questions": ["private"]}
    await db_session.commit()
    assert (await client.get(path, headers=headers(user))).json()["result"] == {
        "score": 4,
        "max_score": 6,
    }


@pytest.mark.parametrize(("audit", "paid"), [(False, False), (True, True)])
async def test_database_requires_exactly_one_quota_source(
    client, db_session, audit, paid
):
    await seed_audit_sets(db_session)
    user = await register(client, "constraint@example.com")
    trial_id = await db_session.scalar(select(Audit.id))
    period = await grant_premium(db_session, user["user"]["id"])
    db_session.add(
        AiCheckReservation(
            audit_id=trial_id if audit else None,
            subscription_id=period.id if paid else None,
            exam_part="written",
            exam_number=35,
            status="pending",
        )
    )
    with pytest.raises(IntegrityError, match="ck_ai_check_period"):
        await db_session.commit()
    await db_session.rollback()


async def test_failure_releases_quota_and_zero_score_spends_one(
    client, db_session, monkeypatch
):
    await seed_audit_sets(db_session)
    user = await register(client, "failure@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, _ = await make_letter(db_session)
    data = {"task_id": task.id, "exam_task_id": exam.id, "letter_text": "word " * 95}
    responses = iter(
        ["{}", json.dumps({"k1": 0, "k2": 1, "k3": 2, "k4": 1, "feedback": []})]
    )

    async def grade(*args):
        return next(responses)

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", grade)
    for code, used in [(502, 0), (200, 1)]:
        response = await client.post(
            "/ai/letters/check", headers=headers(user), json=data
        )
        assert response.status_code == code, response.text
        assert (await access(client, user))["ai_checks"]["letter"] == {
            "limit": 15,
            "pending": 0,
            "used": used,
            "remaining": 15 - used,
        }
        assert await db_session.scalar(select(func.count(TaskAttempt.id))) == used
    assert response.json()["total_score"] == 0


async def test_audit_and_paid_reservations_cannot_duplicate_one_training_item(
    client, db_session
):
    await seed_audit_sets(db_session)
    user = await register(client, "same-item@example.com")
    uid = user["user"]["id"]
    _, exam, _ = await make_letter(db_session)
    item = (await create_training(client, user, [exam.id])).json()["items"][0]["id"]
    service = AccessService(db_session)
    check_id = await service.reserve_ai_check(uid, "written", 35, training_item_id=item)
    await grant_premium(db_session, uid)
    with pytest.raises(AiCheckLimitError):
        await service.reserve_ai_check(uid, "written", 35, training_item_id=item)
    assert (await access(client, user))["ai_checks"]["letter"]["remaining"] == 15
    await release_ai_check(db_session, check_id)
    await service.reserve_ai_check(uid, "written", 35, training_item_id=item)
    assert (await access(client, user))["ai_checks"]["letter"]["remaining"] == 14


async def test_bank_request_commits_expired_audit_even_when_access_denied(
    client, db_session
):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=6), completed=0
    )
    audit_id = audit.id
    response = await client.get(
        "/get_task/tasks_by_exam_number/35/written", headers=headers(user)
    )
    assert response.status_code == 403
    sessions = async_sessionmaker(db_session.bind, expire_on_commit=False)
    async with sessions() as other:
        assert (await other.get(Audit, audit_id)).status == "completed"


async def test_old_audit_credit_prevents_second_charge_without_reservation(
    client, db_session
):
    user, audit, _ = await prepare_audit(
        client, db_session, age=timedelta(days=1), completed=71
    )
    assert audit.status == "in_progress"
    state = await access(client, user)
    assert all(quota["used"] == 1 for quota in state["ai_checks"].values())
    with pytest.raises(AiCheckLimitError):
        await AccessService(db_session).reserve_ai_check(
            user["user"]["id"], "written", 35
        )
