import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import ExamTaskResult, TaskAttempt, TaskItemAnswer
from backend.app.models.training import Training, TrainingItem

pytestmark = pytest.mark.anyio


async def register(client: AsyncClient, email: str) -> dict:
    response = await client.post(
        "/auth/register", json={"email": email, "password": "strong-password"}
    )
    assert response.status_code == 201
    return response.json()


def headers(user: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {user['access_token']}"}


async def make_tasks(db: AsyncSession):
    task = Task(exam_part="written", task_type="listening_1_4", instruction="Listen")
    other = Task(exam_part="written", task_type="grammar_20_28", instruction="Write")
    db.add_all([task, other])
    await db.flush()
    first = ExamTask(task_id=task.id, exam_number=1)
    second = ExamTask(task_id=task.id, exam_number=2)
    third = ExamTask(task_id=other.id, exam_number=23)
    db.add_all([first, second, third])
    await db.flush()
    item = TaskItem(
        task_id=task.id, exam_task_id=first.id, exam_number=1,
        position=1, prompt="Choose", correct_answers=["2"],
    )
    db.add(item)
    await db.commit()
    return task, other, first, second, third, item


async def create_training(client: AsyncClient, user: dict, ids: list[int]):
    return await client.post(
        "/training/create", headers=headers(user), json={"exam_task_ids": ids}
    )


async def test_create_training_saves_owner_order_and_task_ids(client, db_session):
    user = await register(client, "training-owner@example.com")
    task, other, first, second, third, _ = await make_tasks(db_session)
    response = await create_training(client, user, [third.id, first.id, second.id])
    assert response.status_code == 200
    body = response.json()
    assert body["selection_mode"] == "manual"
    assert [row["exam_task_id"] for row in body["items"]] == [third.id, first.id, second.id]
    assert [row["task_id"] for row in body["items"]] == [other.id, task.id, task.id]
    assert [row["position"] for row in body["items"]] == [1, 2, 3]
    assert len({row["id"] for row in body["items"]}) == 3
    assert all(row["id"] is not None for row in body["items"])
    saved = await db_session.get(Training, body["id"])
    assert saved.user_id == user["user"]["id"]
    assert saved.planned_minutes is None
    stored = (await db_session.scalars(
        select(TrainingItem).where(TrainingItem.training_id == saved.id).order_by(TrainingItem.position)
    )).all()
    assert [row.id for row in stored] == [row["id"] for row in body["items"]]
    assert [row.exam_task_id for row in stored] == [third.id, first.id, second.id]


@pytest.mark.parametrize("kind", ["empty", "duplicate", "unknown", "mixed_unknown"])
async def test_invalid_training_is_rejected_without_writes(client, db_session, kind):
    user = await register(client, "invalid-training@example.com")
    _, _, first, _, _, _ = await make_tasks(db_session)
    choices = {"empty": [], "duplicate": [first.id, first.id],
               "unknown": [999999999], "mixed_unknown": [first.id, 999999999]}
    response = await create_training(client, user, choices[kind])
    assert response.status_code == 422
    assert await db_session.scalar(select(func.count(Training.id))) == 0
    assert await db_session.scalar(select(func.count(TrainingItem.id))) == 0


async def test_create_training_requires_login(client):
    response = await client.post("/training/create", json={"exam_task_ids": [1]})
    assert response.status_code == 401


async def test_training_creation_rolls_back_on_commit_failure(client, db_session, monkeypatch):
    user = await register(client, "rollback-training@example.com")
    _, _, first, _, _, _ = await make_tasks(db_session)
    async def fail_commit():
        raise RuntimeError("simulated commit failure")
    monkeypatch.setattr(db_session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        await create_training(client, user, [first.id])
    assert await db_session.scalar(select(func.count(Training.id))) == 0
    assert await db_session.scalar(select(func.count(TrainingItem.id))) == 0


async def test_answer_is_linked_to_training_and_result(client, db_session):
    user = await register(client, "training-answer@example.com")
    task, _, first, _, _, item = await make_tasks(db_session)
    training = await create_training(client, user, [first.id])
    training_item_id = training.json()["items"][0]["id"]
    response = await client.post("/answer_task/answer", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": first.id, "training_item_id": training_item_id,
        "answers": [{"task_item_id": item.id, "answer": "2"}],
    })
    assert response.status_code == 200
    assert response.json()["total_score"] == 1
    attempt = await db_session.scalar(select(TaskAttempt))
    assert attempt.training_item_id == training_item_id
    assert attempt.mode.value == "training"
    assert attempt.user_id == user["user"]["id"]
    result = await db_session.scalar(select(ExamTaskResult))
    answer = await db_session.scalar(select(TaskItemAnswer))
    assert (result.attempt_id, result.exam_task_id, result.score) == (attempt.id, first.id, 1)
    assert (answer.exam_task_result_id, answer.answer, answer.is_correct) == (result.id, "2", True)


@pytest.mark.parametrize("kind", ["other_user", "different_number", "unknown"])
async def test_rejects_invalid_training_item_without_attempt(client, db_session, kind):
    owner = await register(client, "training-owner-check@example.com")
    stranger = await register(client, "training-stranger@example.com")
    task, _, first, second, _, item = await make_tasks(db_session)
    training = await create_training(client, owner, [first.id, second.id])
    first_id, second_id = [row["id"] for row in training.json()["items"]]
    training_item_id = {"other_user": first_id, "different_number": second_id,
                        "unknown": 999999999}[kind]
    user = stranger if kind == "other_user" else owner
    response = await client.post("/answer_task/answer", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": first.id, "training_item_id": training_item_id,
        "answers": [{"task_item_id": item.id, "answer": "2"}],
    })
    assert response.status_code == 400
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0
    assert await db_session.scalar(select(func.count(ExamTaskResult.id))) == 0


async def test_same_task_in_different_trainings_is_allowed(client, db_session):
    user = await register(client, "two-trainings@example.com")
    task, _, first, _, _, item = await make_tasks(db_session)
    one = await create_training(client, user, [first.id])
    two = await create_training(client, user, [first.id])
    for training in (one, two):
        response = await client.post("/answer_task/answer", headers=headers(user), json={
            "task_id": task.id, "exam_task_id": first.id,
            "training_item_id": training.json()["items"][0]["id"],
            "answers": [{"task_item_id": item.id, "answer": "2"}],
        })
        assert response.status_code == 200
    attempts = (await db_session.scalars(select(TaskAttempt))).all()
    assert len(attempts) == 2
    assert attempts[0].training_item_id != attempts[1].training_item_id


async def test_repeated_training_answer_is_rejected_without_new_records(client, db_session):
    user = await register(client, "repeat-training@example.com")
    task, _, first, _, _, item = await make_tasks(db_session)
    training = await create_training(client, user, [first.id])
    payload = {
        "task_id": task.id,
        "exam_task_id": first.id,
        "training_item_id": training.json()["items"][0]["id"],
        "answers": [{"task_item_id": item.id, "answer": "2"}],
    }
    initial = await client.post("/answer_task/answer", headers=headers(user), json=payload)
    repeated = await client.post("/answer_task/answer", headers=headers(user), json=payload)
    assert initial.status_code == 200
    assert repeated.status_code == 409
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1
    assert await db_session.scalar(select(func.count(ExamTaskResult.id))) == 1
    assert await db_session.scalar(select(func.count(TaskItemAnswer.id))) == 1


async def test_standalone_answers_can_be_repeated_and_keep_free_practice_mode(client, db_session):
    user = await register(client, "standalone-repeat@example.com")
    task, _, first, _, _, item = await make_tasks(db_session)
    payload = {
        "task_id": task.id,
        "exam_task_id": first.id,
        "answers": [{"task_item_id": item.id, "answer": "2"}],
    }
    for _ in range(2):
        response = await client.post("/answer_task/answer", headers=headers(user), json=payload)
        assert response.status_code == 200
    attempts = (await db_session.scalars(select(TaskAttempt))).all()
    assert len(attempts) == 2
    assert all(attempt.training_item_id is None for attempt in attempts)
    assert all(attempt.mode.value == "free_practice" for attempt in attempts)


async def test_finished_training_results_include_unanswered_and_scores(client, db_session):
    user = await register(client, "training-result@example.com")
    task, _, first, second, _, item = await make_tasks(db_session)
    fifth = ExamTask(task_id=task.id, exam_number=5)
    db_session.add(fifth)
    await db_session.commit()
    created = await create_training(client, user, [first.id, second.id, fifth.id])
    training_id = created.json()["id"]
    rows = created.json()["items"]
    answer = await client.post("/answer_task/answer", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": first.id,
        "training_item_id": rows[0]["id"],
        "answers": [{"task_item_id": item.id, "answer": "2"}],
    })
    assert answer.status_code == 200
    before = await client.get(f"/training/get_training_result/{training_id}", headers=headers(user))
    assert before.status_code == 409
    finished = await client.post(f"/training/finish_training/{training_id}", headers=headers(user))
    assert finished.status_code == 200
    result = await client.get(f"/training/get_training_result/{training_id}", headers=headers(user))
    assert result.status_code == 200
    body = result.json()
    assert (body["total_tasks"], body["completed_tasks"], body["total_score"], body["max_score"]) == (3, 1, 1, 7)
    assert [row["training_item_id"] for row in body["items"]] == [row["id"] for row in rows]
    assert [(row["is_completed"], row["score"], row["max_score"]) for row in body["items"]] == [
        (True, 1, 1), (False, 0, 1), (False, 0, 5),
    ]
    second_finish = await client.post(f"/training/finish_training/{training_id}", headers=headers(user))
    assert second_finish.status_code == 409
    late_answer = await client.post("/answer_task/answer", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": first.id,
        "training_item_id": rows[0]["id"],
        "answers": [{"task_item_id": item.id, "answer": "2"}],
    })
    assert late_answer.status_code == 409
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1


async def test_training_result_and_finish_require_owner(client, db_session):
    owner = await register(client, "results-owner@example.com")
    other = await register(client, "results-other@example.com")
    _, _, first, _, _, _ = await make_tasks(db_session)
    created = await create_training(client, owner, [first.id])
    training_id = created.json()["id"]
    assert (await client.get(f"/training/get_training_result/{training_id}", headers=headers(other))).status_code == 404
    assert (await client.post(f"/training/finish_training/{training_id}", headers=headers(other))).status_code == 404
    training = await db_session.get(Training, training_id)
    assert training.completed_at is None
