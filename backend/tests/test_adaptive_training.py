import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from backend.app.database import get_db
from backend.app.main import app
from backend.app.models.daily_plan import DailyPlan
from backend.app.models.subscription import Subscription
from backend.app.models.task import TaskContentSource, TaskMaterial
from backend.app.models.task_attempt import AttemptMode, TaskAttempt
from backend.app.models.training import Training, TrainingItem, TrainingSelectionMode
from backend.app.planning import PreparationGoal
from backend.app.service.planning_context import personalize_practice
from backend.app.service.subscription import SubscriptionService
from backend.tests.access_helpers import grant_premium
from backend.tests.conftest import TestSessionLocal
from backend.tests.test_daily_plan import add_group
from backend.tests.test_daily_schedule import send_answer, setup_student
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_student_profile import create_profile
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio

AUTOMATIC = "/training/automatic"
WORD_NUMBERS = tuple(range(29, 35))


@pytest.fixture
async def premium(client, db_session):
    await seed_audit_sets(db_session)
    user = await register(client, "adaptive@example.com")
    await grant_premium(db_session, user["user"]["id"])
    return user


async def start(client, user, minutes):
    return await client.post(
        AUTOMATIC, headers=headers(user), json={"minutes": minutes}
    )


async def assert_no_training(db):
    for model in (Training, TrainingItem):
        assert await db.scalar(select(func.count(model.id))) == 0


async def add_words(db, *, digest=None):
    task_id, entries = await add_group(db, "word_formation_29_34", WORD_NUMBERS)
    if digest is not None:
        db.add(
            TaskContentSource(
                task_id=task_id,
                source="test",
                external_id=str(task_id),
                content_sha256=digest,
                review_data={},
            )
        )
    return task_id, entries


async def test_automatic_requires_premium_before_creating_a_training(
    client, db_session
):
    await seed_audit_sets(db_session)
    audit = await register(client, "adaptive-audit@example.com")
    free = await setup_student(
        client, db_session, "adaptive-free@example.com", premium=False
    )
    await add_words(db_session)
    await db_session.commit()
    assert (await client.post(AUTOMATIC, json={"minutes": 10})).status_code == 401
    for user in (audit, free):
        assert (await start(client, user, 10)).status_code == 403
    await assert_no_training(db_session)


async def test_profile_goal_uses_local_exam_day_and_expires_afterwards(
    client, db_session, premium
):
    response = await create_profile(
        client, premium["access_token"], target_grade=5, exam_date="2027-06-01"
    )
    assert response.status_code == 201, response.text
    today = datetime(2027, 5, 31, 21, tzinfo=UTC)
    for offset, expected in ((-1, 1), (0, 0), (24, None)):
        goal, _ = await personalize_practice(
            db_session, premium["user"]["id"], [], as_of=today + timedelta(hours=offset)
        )
        assert goal == PreparationGoal(5, expected)


async def test_real_answers_change_both_previews_but_not_started_training(
    client, db_session, premium
):
    auth = headers(premium)
    fresh_id, _ = await add_words(db_session)
    await db_session.commit()

    async def record_set(seconds):
        task, entries = await add_words(db_session)
        tasks = [{"task_id": task, "exam_task_id": exam.id} for exam, _ in entries]
        await db_session.commit()
        for item in tasks:
            response = await send_answer(
                client, db_session, premium, item, active_seconds=seconds
            )
            assert response.status_code == 200, response.text

    async def preview_minutes():
        response = await client.get("/daily-plan/today?minutes=15", headers=auth)
        assert response.status_code == 200, response.text
        return response.json()["estimated_minutes"]

    assert await preview_minutes() == 6
    for _ in range(3):
        await record_set(100)
    # Three 10-minute observations and the baseline of 6 minutes give 8.
    assert await preview_minutes() == 8
    assert (await start(client, premium, 7)).status_code == 409
    response = await start(client, premium, 8)
    assert response.status_code == 200, response.text
    planned = response.json()
    assert {row["task_id"] for row in planned["items"]} == {fresh_id}
    assert planned["estimated_minutes"] == 8
    await record_set(120)
    assert (await client.get(f"{AUTOMATIC}/active", headers=auth)).json() == planned


async def test_automatic_accepts_only_an_integer_budget(client, db_session, premium):
    await add_words(db_session)
    await db_session.commit()
    for payload in (
        {},
        {"minutes": 0},
        {"minutes": 181},
        {"minutes": True},
        {"minutes": 6.5},
        {"minutes": "15"},
        {"minutes": 15, "exam_task_ids": [1]},
    ):
        response = await client.post(AUTOMATIC, headers=headers(premium), json=payload)
        assert response.status_code == 422, (payload, response.text)
    await assert_no_training(db_session)


async def test_automatic_skips_broken_groups_and_never_splits_a_set(
    client, db_session, premium
):
    await add_group(db_session, "word_formation_29_34", WORD_NUMBERS[:-1])
    await add_group(db_session, "reading_12", (12,), slots=5)
    _, broken = await add_words(db_session)
    broken[-1][1].correct_answers = []
    await db_session.commit()
    assert (await start(client, premium, 180)).status_code == 409
    await assert_no_training(db_session)

    task_id, entries = await add_words(db_session)
    expected = [exam.id for exam, _ in entries]
    await db_session.commit()
    for minutes in (1, 5):
        assert (await start(client, premium, minutes)).status_code == 409
        await assert_no_training(db_session)
    response = await start(client, premium, 180)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["planned_minutes"] == 180
    assert body["estimated_minutes"] == 6
    assert {row["task_id"] for row in body["items"]} == {task_id}
    assert [row["exam_task_id"] for row in body["items"]] == expected


async def test_automatic_training_keeps_matching_and_word_formation_in_order(
    client, db_session, premium
):
    matching_id, matching = await add_group(db_session, "reading_12", (12,), slots=6)
    words_id, words = await add_words(db_session)
    matching_exam_id = matching[0][0].id
    word_ids = [exam.id for exam, _ in words]
    answers = [
        {"task_item_id": item.id, "answer": "wrong" if index == 0 else "yes"}
        for index, (_, item) in enumerate(matching)
    ]
    await db_session.commit()
    response = await start(client, premium, 13)
    assert response.status_code == 200, response.text
    body = response.json()
    training_id = body["id"]
    assert body["selection_mode"] == "automatic"
    assert body["planned_minutes"] == 13
    assert body["estimated_minutes"] == 12
    items = body["items"]
    assert [row["position"] for row in items] == list(range(1, 8))
    assert len({row["id"] for row in items}) == 7
    assert [row["task_id"] for row in items] in (
        [matching_id] + [words_id] * 6,
        [words_id] * 6 + [matching_id],
    )
    word_items = [row for row in items if row["task_id"] == words_id]
    assert [row["exam_task_id"] for row in word_items] == word_ids
    (match,) = [row for row in items if row["task_id"] == matching_id]
    assert match["exam_task_id"] == matching_exam_id
    saved = await db_session.get(Training, training_id)
    assert saved.user_id == premium["user"]["id"]
    assert saved.selection_mode == TrainingSelectionMode.automatic
    assert saved.planned_minutes == 13
    assert await db_session.scalar(select(func.count(DailyPlan.id))) == 0

    auth = headers(premium)
    answer = await client.post(
        "/answer_task/answer",
        headers=auth,
        json={
            "task_id": matching_id,
            "exam_task_id": matching_exam_id,
            "training_item_id": match["id"],
            "answers": answers,
        },
    )
    assert answer.status_code == 200, answer.text
    assert answer.json()["total_score"] == 5
    attempt = (await db_session.scalars(select(TaskAttempt))).one()
    assert attempt.mode == AttemptMode.training
    assert attempt.training_item_id == match["id"]
    assert attempt.daily_plan_task_id is None

    resumed = await start(client, premium, 13)
    assert resumed.status_code == 200, resumed.text
    assert resumed.json()["id"] == training_id
    assert [row["id"] for row in resumed.json()["items"]] == [
        row["id"] for row in items
    ]
    assert (await start(client, premium, 30)).status_code == 409
    assert await db_session.scalar(select(func.count(Training.id))) == 1
    details = await client.get(
        f"/training/get_training_details/{training_id}", headers=auth
    )
    assert details.status_code == 200, details.text
    assert details.json()["completed_tasks"] == 1
    assert details.json()["total_tasks"] == 7
    finished = await client.post(
        f"/training/finish_training/{training_id}", headers=auth
    )
    assert finished.status_code == 200, finished.text
    result = await client.get(
        f"/training/get_training_result/{training_id}", headers=auth
    )
    assert result.status_code == 200, result.text
    scores = result.json()
    assert scores["completed_tasks"] == 1
    assert scores["total_score"] == 5
    assert scores["max_score"] == 12
    assert [row["training_item_id"] for row in scores["items"]] == [
        row["id"] for row in items
    ]

    new_id, _ = await add_words(db_session)
    await db_session.commit()
    following = await start(client, premium, 18)
    assert following.status_code == 200, following.text
    assert following.json()["id"] != training_id
    chosen = {row["task_id"] for row in following.json()["items"]}
    assert new_id in chosen and matching_id not in chosen


async def test_started_daily_plan_reserves_its_content_for_this_student(
    client, db_session, premium
):
    reserved_id, _ = await add_words(db_session, digest="a" * 64)
    await db_session.commit()
    auth = headers(premium)
    started = await client.post("/daily-plan/start", headers=auth, json={"minutes": 15})
    assert started.status_code == 200, started.text
    assert {
        row["task_id"] for step in started.json()["steps"] for row in step["items"]
    } == {reserved_id}
    await add_words(db_session, digest="a" * 64)
    await db_session.commit()
    assert (await start(client, premium, 6)).status_code == 409
    await assert_no_training(db_session)

    available_id, _ = await add_words(db_session, digest="b" * 64)
    await db_session.commit()
    response = await start(client, premium, 12)
    assert response.status_code == 200, response.text
    assert {row["task_id"] for row in response.json()["items"]} == {available_id}
    assert (
        await client.get("/daily-plan/today", headers=auth)
    ).json() == started.json()


async def test_recent_wrong_answer_excludes_the_whole_group_only_for_its_owner(
    client, db_session, premium
):
    other = await register(client, "adaptive-other@example.com")
    await grant_premium(db_session, other["user"]["id"])
    task_id, entries = await add_words(db_session, digest="c" * 64)
    await add_words(db_session, digest="c" * 64)
    await db_session.commit()
    task = {"task_id": task_id, "exam_task_id": entries[0][0].id}
    answer = await send_answer(client, db_session, premium, task, text="wrong")
    assert answer.status_code == 200, answer.text
    assert (await start(client, premium, 12)).status_code == 409
    await assert_no_training(db_session)

    response = await start(client, other, 12)
    assert response.status_code == 200, response.text
    other_plan = response.json()
    assert len(other_plan["items"]) == 6
    assert len({row["task_id"] for row in other_plan["items"]}) == 1
    details = await client.get(
        f"/training/get_training_details/{other_plan['id']}", headers=headers(premium)
    )
    assert details.status_code == 404
    assert (await start(client, premium, 12)).status_code == 409


async def test_two_simultaneous_starts_create_one_automatic_training(
    client, db_session, premium, monkeypatch
):
    await add_words(db_session)
    await add_words(db_session)
    await db_session.commit()

    # Concurrent requests must have independent transactions, as in production.
    async def request_db():
        async with TestSessionLocal(autoflush=False) as db:
            yield db

    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, get_db, request_db)
        first, second = await asyncio.wait_for(
            asyncio.gather(start(client, premium, 6), start(client, premium, 6)),
            timeout=10,
        )
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    assert await db_session.scalar(select(func.count(Training.id))) == 1
    assert await db_session.scalar(select(func.count(TrainingItem.id))) == 6


async def test_active_lookup_and_reverse_daily_exclusion(client, db_session, premium):
    auth = headers(premium)
    lookup = f"{AUTOMATIC}/active"
    assert (await client.get(lookup, headers=auth)).json() is None
    original, _ = await add_words(db_session, digest="a" * 64)
    await add_words(db_session, digest="a" * 64)
    available, _ = await add_words(db_session, digest="b" * 64)
    await db_session.commit()
    body = (await start(client, premium, 6)).json()
    assert body["items"][0]["task_id"] == original
    assert (await client.get(lookup, headers=auth)).json() == body
    daily = await client.post("/daily-plan/start", headers=auth, json={"minutes": 15})
    assert daily.status_code == 200, daily.text
    assert {
        item["task_id"] for step in daily.json()["steps"] for item in step["items"]
    } == {available}
    finish = await client.post(f"/training/finish_training/{body['id']}", headers=auth)
    assert finish.status_code == 200
    assert (await client.get(lookup, headers=auth)).json() is None


async def test_expired_premium_keeps_results_and_manual_practice(
    client, db_session, premium
):
    auth = headers(premium)
    task, entries = await add_words(db_session)
    await db_session.commit()
    training = (await start(client, premium, 6)).json()
    user_id = premium["user"]["id"]
    payment = await db_session.scalar(
        select(Subscription.payment_id).where(Subscription.user_id == user_id)
    )
    await SubscriptionService(db_session).revoke(user_id, payment)
    assert (await start(client, premium, 6)).status_code == 403
    assert (await client.get(f"{AUTOMATIC}/active", headers=auth)).status_code == 403
    details_path = f"/training/get_training_details/{training['id']}"
    assert (await client.get(details_path, headers=auth)).status_code == 403
    exam, item = entries[0]
    payload = {
        "task_id": task,
        "exam_task_id": exam.id,
        "training_item_id": training["items"][0]["id"],
        "answers": [{"task_item_id": item.id, "answer": "yes"}],
    }
    rejected = await client.post("/answer_task/answer", headers=auth, json=payload)
    assert rejected.status_code == 403
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0
    done = await client.post(
        f"/training/finish_training/{training['id']}", headers=auth
    )
    assert done.status_code == 200
    assert (await client.get(details_path, headers=auth)).status_code == 200
    result = await client.get(
        f"/training/get_training_result/{training['id']}", headers=auth
    )
    assert result.status_code == 200
    assert result.json()["completed_tasks"] == 0

    manual = await client.post(
        "/training/create", headers=auth, json={"exam_task_ids": [exam.id]}
    )
    assert manual.status_code == 200
    payload["training_item_id"] = manual.json()["items"][0]["id"]
    assert (
        await client.post("/answer_task/answer", headers=auth, json=payload)
    ).status_code == 200


async def test_two_different_planners_start_concurrently(
    client, db_session, premium, monkeypatch
):
    for _ in range(4):
        await add_words(db_session)
    await db_session.commit()

    async def request_db():
        async with TestSessionLocal(autoflush=False) as db:
            yield db

    with monkeypatch.context() as patch:
        patch.setitem(app.dependency_overrides, get_db, request_db)
        daily, automatic = await asyncio.wait_for(
            asyncio.gather(
                client.post(
                    "/daily-plan/start", headers=headers(premium), json={"minutes": 15}
                ),
                start(client, premium, 12),
            ),
            timeout=10,
        )
    assert daily.status_code == automatic.status_code == 200, (
        daily.text,
        automatic.text,
    )
    daily_ids = {
        row["task_id"] for step in daily.json()["steps"] for row in step["items"]
    }
    automatic_ids = {row["task_id"] for row in automatic.json()["items"]}
    assert daily_ids and automatic_ids and daily_ids.isdisjoint(automatic_ids)


@pytest.mark.parametrize("path", ["  ", "/tmp/file.mp3", "media/../private.mp3"])
async def test_listening_requires_usable_audio(client, db_session, premium, path):
    task_id, _ = await add_group(db_session, "listening_1_4", (1, 2, 3, 4), audio=True)
    file = await db_session.scalar(
        select(TaskMaterial).where(TaskMaterial.task_id == task_id)
    )
    file.file_path = path
    await db_session.commit()
    assert (await start(client, premium, 15)).status_code == 409
    await assert_no_training(db_session)
    file.file_path = "media/listening/example.mp3"
    await db_session.commit()
    response = await start(client, premium, 15)
    assert response.status_code == 200, response.text
    assert len(response.json()["items"]) == 4
