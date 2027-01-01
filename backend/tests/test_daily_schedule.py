import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from backend.app.exceptions.exception_classes import TrainingItemAlreadyAnsweredError
from backend.app.models.audit import Audit
from backend.app.models.daily_plan import DailyPlan, DailyPlanStep, DailyPlanTask
from backend.app.models.task import TaskItem
from backend.app.models.task_attempt import AttemptMode, TaskAttempt
from backend.app.schemas.task import TaskAnswerRequest
from backend.app.service import daily_schedule
from backend.app.service.daily_plan import DailyPlanService
from backend.app.service.daily_schedule import DailyScheduleService
from backend.app.service.tasks_answer import TaskAnswerService
from backend.tests.access_helpers import grant_premium
from backend.tests.conftest import TestSessionLocal
from backend.tests.test_daily_plan import add_group, lesson, publish_catalog
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio


async def setup_student(client, db, email, *, premium=True):
    student = await register(client, email)
    user_id = student["user"]["id"]
    audit = await db.scalar(select(Audit).where(Audit.user_id == user_id))
    audit.status = "completed"
    audit.completed_at = datetime.now(UTC)
    await db.commit()
    if premium:
        await grant_premium(db, user_id)
    return student


async def send_answer(client, db, user, task, text="yes", **extra):
    question = await db.scalar(
        select(TaskItem).where(TaskItem.exam_task_id == task["exam_task_id"])
    )
    payload = {
        "task_id": task["task_id"],
        "exam_task_id": task["exam_task_id"],
        "answers": [{"task_item_id": question.id, "answer": text}],
        **extra,
    }
    if task.get("daily_plan_task_id") is not None:
        payload["daily_plan_task_id"] = task["daily_plan_task_id"]
    return await client.post("/answer_task/answer", headers=headers(user), json=payload)


@pytest.mark.parametrize("minutes", [15, 30])
async def test_live_preview_then_frozen_start_and_graded_daily_progress(
    client, db_session, minutes
):
    await seed_audit_sets(db_session)
    user = await setup_student(client, db_session, "daily-owner@example.com")
    other = await setup_student(client, db_session, "daily-other@example.com")
    for _ in range(3):
        await add_group(db_session)
    await db_session.commit()
    auth = headers(user)
    # Match the session used by the running application.
    db_session.autoflush = False
    initial = (await client.get(f"/daily-plan/today?minutes={minutes}", headers=auth)).json()
    assert initial["id"] is None and initial["status"] == "preview"
    assert await db_session.scalar(select(func.count(DailyPlan.id))) == 0

    solved = initial["steps"][0]["items"][0]
    assert (await send_answer(client, db_session, user, solved)).status_code == 200
    proposal = (await client.get(f"/daily-plan/today?minutes={minutes}", headers=auth)).json()
    assert solved["exam_task_id"] not in {
        task["exam_task_id"] for task in proposal["steps"][0]["items"]
    }

    started_response = await client.post(
        "/daily-plan/start", headers=auth, json={"minutes": minutes}
    )
    assert started_response.status_code == 200, started_response.text
    started = started_response.json()
    today_id = started["id"]
    assert started["status"] == "in_progress" and started["budget_minutes"] == minutes
    practice = started["steps"][0]
    first, second = practice["items"]
    assert first["daily_plan_task_id"] and not first["is_answered"]
    assert (
        await client.get(f"/daily-plan/{today_id}", headers=headers(other))
    ).status_code == 404
    assert (await send_answer(client, db_session, other, first)).status_code == 400
    assert (
        await send_answer(client, db_session, user, first, text="   ")
    ).status_code == 400
    assert (
        await send_answer(client, db_session, user, first, audit_item_id=1)
    ).status_code == 400

    assert (
        await send_answer(client, db_session, user, first, text="wrong")
    ).status_code == 200
    assert (await send_answer(client, db_session, user, first)).status_code == 409
    attempt = await db_session.scalar(
        select(TaskAttempt).where(
            TaskAttempt.daily_plan_task_id == first["daily_plan_task_id"]
        )
    )
    assert attempt.mode is AttemptMode.daily and attempt.user_id == user["user"]["id"]
    restart = (
        await client.post("/daily-plan/start", headers=auth, json={"minutes": 60})
    ).json()
    assert restart["id"] == today_id and restart["budget_minutes"] == minutes
    assert [task["daily_plan_task_id"] for task in restart["steps"][0]["items"]] == [
        first["daily_plan_task_id"],
        second["daily_plan_task_id"],
    ]
    assert (
        restart["steps"][0]["items"][0]["is_answered"]
        and restart["completed_steps"] == 0
    )
    assert (
        await client.post(
            f"/daily-plan/{today_id}/steps/{practice['id']}/complete", headers=auth
        )
    ).status_code == 409
    assert (await send_answer(client, db_session, user, second)).status_code == 200
    done = (await client.get(f"/daily-plan/{today_id}", headers=auth)).json()
    assert done["status"] == "completed" and done["completed_steps"] == 1


async def test_completed_error_review_and_theory_affect_tomorrow_but_keep_snapshot(
    client, db_session, tmp_path, monkeypatch
):
    await seed_audit_sets(db_session)
    user = await setup_student(client, db_session, "daily-learning@example.com")
    source_id, (source,) = await add_group(db_session)
    for _ in range(2):
        await add_group(db_session)
    await db_session.commit()
    auth = headers(user)
    assert (
        await send_answer(
            client,
            db_session,
            user,
            {"task_id": source_id, "exam_task_id": source[0].id},
            "wrong",
        )
    ).status_code == 200

    content = lesson("grammar_20_28", "past_simple")
    catalog = publish_catalog(tmp_path, [content])
    monkeypatch.setattr(
        daily_schedule,
        "DailyPlanService",
        lambda db: DailyPlanService(db, theory_catalog_path=catalog),
    )
    now = datetime.now(UTC)
    monkeypatch.setattr(daily_schedule, "utc_now", lambda: now)
    started = (
        await client.post("/daily-plan/start", headers=auth, json={"minutes": 15})
    ).json()
    theory, _, errors = started["steps"]
    assert (
        theory["kind"] == "theory"
        and errors["kind"] == "work_on_errors"
        and errors["minutes"] == 3
    )
    assert errors["errors"] == [
        {
            "task_id": source_id,
            "exam_task_id": source[0].id,
            "task_item_id": source[1].id,
            "answer": "wrong",
            "correct_answers": ["yes"],
        }
    ]
    assert errors["items"] == []
    for step in (theory, errors):
        for _ in range(2):
            response = await client.post(
                f"/daily-plan/{started['id']}/steps/{step['id']}/complete", headers=auth
            )
            assert response.status_code == 200, response.text
    assert response.json()["completed_steps"] == 2
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1

    publish_catalog(
        tmp_path,
        [
            {**content, "title": "Новая версия"},
            lesson("grammar_20_28", "present_perfect", position=2),
        ],
    )
    saved = (await client.get("/daily-plan/today?minutes=30", headers=auth)).json()
    assert (
        saved["id"] == started["id"]
        and saved["steps"][0]["lesson"]["title"] == content["title"]
    )
    now += timedelta(days=1)
    tomorrow = (await client.get("/daily-plan/today?minutes=15", headers=auth)).json()
    resumed = (await client.get(f"/daily-plan/{started['id']}", headers=auth)).json()
    assert resumed == saved
    assert tomorrow["id"] is None
    assert [step["kind"] for step in tomorrow["steps"]] == ["theory", "practice"]
    assert tomorrow["steps"][0]["lesson"]["id"] == "grammar_20_28.present_perfect"


async def assert_daily_access_denied(client, db, user, plan_id, step_id, task):
    auth = headers(user)
    assert (await client.get("/daily-plan/today", headers=auth)).status_code == 403
    assert (
        await client.post("/daily-plan/start", headers=auth, json={})
    ).status_code == 403
    assert (await client.get(f"/daily-plan/{plan_id}", headers=auth)).status_code == 403
    assert (
        await client.post(
            f"/daily-plan/{plan_id}/steps/{step_id}/complete", headers=auth
        )
    ).status_code == 403
    assert (await send_answer(client, db, user, task)).status_code == 403
    assert await db.scalar(select(func.count(TaskAttempt.id))) == 0


async def test_unauthenticated_student_cannot_start(client):
    assert (await client.get("/daily-plan/today")).status_code == 401
    assert (await client.post("/daily-plan/start", json={})).status_code == 401


@pytest.mark.parametrize("state", ["active_audit", "free", "no_audit"])
async def test_without_premium_only_standalone_answers_are_saved(
    client, db_session, monkeypatch, state
):
    if state == "no_audit":
        monkeypatch.setattr(
            "backend.app.service.auth.AuditService.create_audit",
            AsyncMock(return_value=None),
        )
    else:
        await seed_audit_sets(db_session)
    email = "daily-without-premium@example.com"
    if state == "free":
        user = await setup_student(client, db_session, email, premium=False)
    else:
        user = await register(client, email)
    task_id, ((exam, _),) = await add_group(db_session)
    await db_session.commit()
    task = {"task_id": task_id, "exam_task_id": exam.id}
    await assert_daily_access_denied(
        client, db_session, user, 1, 1, {**task, "daily_plan_task_id": 1}
    )
    assert await db_session.scalar(select(func.count(DailyPlan.id))) == 0
    response = await send_answer(client, db_session, user, task)
    assert response.status_code == 200, response.text
    attempt = (await db_session.scalars(select(TaskAttempt))).one()
    assert attempt.user_id == user["user"]["id"]
    assert attempt.mode is AttemptMode.free_practice
    assert attempt.daily_plan_task_id is None


@pytest.mark.parametrize("state", ["expired", "revoked"])
async def test_lost_premium_blocks_reading_and_changing_a_saved_plan(
    client, db_session, tmp_path, monkeypatch, state
):
    await seed_audit_sets(db_session)
    user = await setup_student(
        client, db_session, "daily-lost-premium@example.com", premium=False
    )
    period = await grant_premium(db_session, user["user"]["id"])
    await add_group(db_session)
    await db_session.commit()
    catalog = publish_catalog(tmp_path, [lesson("grammar_20_28", "past_simple")])
    monkeypatch.setattr(
        daily_schedule,
        "DailyPlanService",
        lambda db: DailyPlanService(db, theory_catalog_path=catalog),
    )
    started = await client.post(
        "/daily-plan/start", headers=headers(user), json={"minutes": 15}
    )
    assert started.status_code == 200, started.text
    plan = started.json()
    theory, practice = plan["steps"]
    assert theory["kind"] == "theory"
    task = practice["items"][0]
    assert task["daily_plan_task_id"] is not None

    now = datetime.now(UTC)
    if state == "expired":
        period.starts_at = now - timedelta(days=31)
        period.ends_at = now - timedelta(seconds=1)
    else:
        period.revoked_at = now
    await db_session.commit()

    await assert_daily_access_denied(
        client, db_session, user, plan["id"], theory["id"], task
    )
    assert await db_session.scalar(select(func.count(DailyPlan.id))) == 1
    completed = await db_session.scalars(
        select(DailyPlanStep.completed_at).where(DailyPlanStep.id == theory["id"])
    )
    assert completed.one() is None


async def test_concurrent_starts_create_one_snapshot(client, db_session):
    await seed_audit_sets(db_session)
    user = await setup_student(client, db_session, "daily-concurrent@example.com")
    await add_group(db_session)
    await db_session.commit()
    user_id = user["user"]["id"]

    async def start(minutes):
        async with TestSessionLocal() as db:
            return await DailyScheduleService(db).start(user_id, minutes)

    first, second = await asyncio.gather(start(15), start(30))
    assert first == second
    for model in (DailyPlan, DailyPlanStep, DailyPlanTask):
        assert await db_session.scalar(select(func.count(model.id))) == 1


async def test_concurrent_daily_answers_create_one_graded_attempt(client, db_session):
    await seed_audit_sets(db_session)
    user = await setup_student(client, db_session, "daily-double-answer@example.com")
    task_id, ((exam, question),) = await add_group(db_session)
    await db_session.commit()
    started = (
        await client.post(
            "/daily-plan/start", headers=headers(user), json={"minutes": 15}
        )
    ).json()
    daily_id = started["steps"][0]["items"][0]["daily_plan_task_id"]
    user_id = user["user"]["id"]

    async def submit():
        async with TestSessionLocal() as db:
            try:
                await TaskAnswerService(db).answer_task(
                    task_id,
                    exam.id,
                    [TaskAnswerRequest(task_item_id=question.id, answer="yes")],
                    user_id,
                    daily_plan_task_id=daily_id,
                )
            except TrainingItemAlreadyAnsweredError:
                return "duplicate"
            return "graded"

    assert sorted(await asyncio.gather(submit(), submit())) == ["duplicate", "graded"]
    assert (
        await db_session.scalar(
            select(func.count(TaskAttempt.id)).where(
                TaskAttempt.daily_plan_task_id == daily_id
            )
        )
        == 1
    )
