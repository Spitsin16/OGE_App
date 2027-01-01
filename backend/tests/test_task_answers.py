import pytest
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import ExamTaskResult, TaskAttempt, TaskItemAnswer

pytestmark = pytest.mark.anyio


async def register(client: AsyncClient, email: str = "answer-test@example.com") -> dict:
    response = await client.post("/auth/register", json={"email": email, "password": "strong-password"})
    assert response.status_code == 201
    return response.json()


def headers(registration: dict) -> dict[str, str]:
    return {"Authorization": f"Bearer {registration['access_token']}"}


async def create_number(db: AsyncSession, exam_number: int, keys: list[list[str]], *, task_type: str = "grammar_20_28", exam_part: str = "written"):
    task = Task(exam_part=exam_part, task_type=task_type, instruction="Test task")
    db.add(task)
    await db.flush()
    number = ExamTask(task_id=task.id, exam_number=exam_number)
    db.add(number)
    await db.flush()
    items = []
    for position, allowed_answers in enumerate(keys, start=1):
        item = TaskItem(task_id=task.id, exam_task_id=number.id, exam_number=exam_number,
                        position=position, prompt=f"Item {position}", correct_answers=allowed_answers)
        db.add(item)
        items.append(item)
    await db.commit()
    return task, number, items


async def submit(client: AsyncClient, user: dict, task: Task, number: ExamTask, answers: list[dict]):
    return await client.post("/answer_task/answer", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": number.id, "answers": answers,
    })


async def counts(db: AsyncSession) -> tuple[int, int, int]:
    values = []
    for model in (TaskAttempt, ExamTaskResult, TaskItemAnswer):
        values.append(await db.scalar(select(func.count(model.id))))
    return tuple(values)


@pytest.mark.parametrize(("number", "answer", "expected"), [(1, "1", 1), (6, "wrong", 0), (23, "  HAVE LOST  ", 1)])
async def test_single_answer_scores_and_persists(client: AsyncClient, db_session: AsyncSession, number: int, answer: str, expected: int):
    user = await register(client)
    keys = [["have lost", "lost"]] if number == 23 else [["1"]]
    task, exam, items = await create_number(db_session, number, keys)
    response = await submit(client, user, task, exam, [{"task_item_id": items[0].id, "answer": answer}])
    assert response.status_code == 200
    body = response.json()
    assert (body["total_score"], body["max_score"]) == (expected, 1)
    assert body["answers"] == [{
        "task_item_id": items[0].id, "is_correct": bool(expected),
        "score": expected, "correct_answers": keys[0],
    }]
    attempt = await db_session.scalar(select(TaskAttempt))
    result = await db_session.scalar(select(ExamTaskResult))
    saved = await db_session.scalar(select(TaskItemAnswer))
    assert (attempt.user_id, attempt.task_id, attempt.mode.value) == (user["user"]["id"], task.id, "free_practice")
    assert (result.attempt_id, result.exam_task_id, result.score, result.max_score) == (attempt.id, exam.id, expected, 1)
    assert (saved.exam_task_result_id, saved.task_item_id, saved.answer, saved.is_correct) == (result.id, items[0].id, answer, bool(expected))


@pytest.mark.parametrize(("number", "size"), [(5, 5), (12, 6)])
async def test_matching_scores_each_item_in_any_input_order_and_saves_skips(client: AsyncClient, db_session: AsyncSession, number: int, size: int):
    user = await register(client)
    task, exam, items = await create_number(db_session, number, [[str(i)] for i in range(1, size + 1)])
    submitted = [{"task_item_id": item.id, "answer": str(i)} for i, item in enumerate(items, 1)]
    submitted[1]["answer"] = "wrong"
    submitted[2]["answer"] = "   "
    submitted.pop(3)
    response = await submit(client, user, task, exam, list(reversed(submitted)))
    assert response.status_code == 200
    body = response.json()
    assert body["max_score"] == size
    assert body["total_score"] == size - 3
    results = {row["task_item_id"]: row for row in body["answers"]}
    assert len(results) == size
    assert results[items[1].id]["is_correct"] is False
    assert results[items[2].id]["is_correct"] is None
    assert results[items[3].id]["is_correct"] is None
    assert results[items[1].id]["correct_answers"] == ["2"]
    assert results[items[2].id]["correct_answers"] == []
    assert results[items[3].id]["correct_answers"] == []
    saved = (await db_session.scalars(select(TaskItemAnswer))).all()
    saved_by_id = {row.task_item_id: row for row in saved}
    assert len(saved_by_id) == size
    assert saved_by_id[items[2].id].answer is None
    assert saved_by_id[items[3].id].answer is None
    assert saved_by_id[items[1].id].answer == "wrong"


async def test_an_alternative_key_is_accepted(client: AsyncClient, db_session: AsyncSession):
    user = await register(client)
    task, exam, items = await create_number(db_session, 23, [["have lost", "lost"]])
    response = await submit(client, user, task, exam, [{"task_item_id": items[0].id, "answer": "lost"}])
    assert response.status_code == 200
    assert response.json()["total_score"] == 1


async def test_case_insensitivity_applies_to_answer_and_stored_key(client: AsyncClient, db_session: AsyncSession):
    user = await register(client)
    task, exam, items = await create_number(db_session, 23, [["Hello"]])
    response = await submit(client, user, task, exam, [{"task_item_id": items[0].id, "answer": "hello"}])
    assert response.status_code == 200
    assert response.json()["total_score"] == 1


@pytest.mark.parametrize("bad_kind", ["unknown", "duplicate"])
async def test_rejects_bad_item_ids_without_writing_attempt(client: AsyncClient, db_session: AsyncSession, bad_kind: str):
    user = await register(client)
    task, exam, items = await create_number(db_session, 23, [["word"]])
    answer = {"task_item_id": items[0].id, "answer": "word"}
    answers = [answer, answer] if bad_kind == "duplicate" else [{"task_item_id": 999999999, "answer": "word"}]
    response = await submit(client, user, task, exam, answers)
    assert response.status_code == 400
    assert await counts(db_session) == (0, 0, 0)


async def test_number_from_another_group_is_rejected(client: AsyncClient, db_session: AsyncSession):
    user = await register(client)
    first, _, _ = await create_number(db_session, 1, [["1"]])
    _, second_exam, _ = await create_number(db_session, 2, [["2"]])
    response = await submit(client, user, first, second_exam, [])
    assert response.status_code == 404
    assert await counts(db_session) == (0, 0, 0)


@pytest.mark.parametrize(("part", "task_type", "number"), [("oral", "speaking_interview", 2), ("written", "writing_35", 35)])
async def test_ai_tasks_are_not_checked_by_keys(client: AsyncClient, db_session: AsyncSession, part: str, task_type: str, number: int):
    user = await register(client)
    task, exam, items = await create_number(db_session, number, [["example"]], task_type=task_type, exam_part=part)
    response = await submit(client, user, task, exam, [{"task_item_id": items[0].id, "answer": "example"}])
    assert response.status_code == 400
    assert await counts(db_session) == (0, 0, 0)


async def test_requires_authentication(client: AsyncClient):
    response = await client.post("/answer_task/answer", json={"task_id": 1, "exam_task_id": 1, "answers": []})
    assert response.status_code == 401


async def test_unknown_task_type_cannot_be_scored_as_known_type(client: AsyncClient, db_session: AsyncSession):
    user = await register(client)
    task, exam, items = await create_number(db_session, 23, [["word"]], task_type="unsupported_format")
    response = await submit(client, user, task, exam, [{"task_item_id": items[0].id, "answer": "word"}])
    assert response.status_code == 400
    assert await counts(db_session) == (0, 0, 0)


async def test_attempts_are_attributed_to_current_user(client: AsyncClient, db_session: AsyncSession):
    first = await register(client, "first-answer-test@example.com")
    second = await register(client, "second-answer-test@example.com")
    task, exam, items = await create_number(db_session, 23, [["word"]])
    answer = [{"task_item_id": items[0].id, "answer": "word"}]
    assert (await submit(client, first, task, exam, answer)).status_code == 200
    assert (await submit(client, second, task, exam, answer)).status_code == 200
    user_ids = (await db_session.scalars(select(TaskAttempt.user_id))).all()
    assert set(user_ids) == {first["user"]["id"], second["user"]["id"]}


async def test_repeated_submissions_are_distinct_attempts(client: AsyncClient, db_session: AsyncSession):
    user = await register(client)
    task, exam, items = await create_number(db_session, 23, [["word"]])
    answer = [{"task_item_id": items[0].id, "answer": "word"}]
    assert (await submit(client, user, task, exam, answer)).status_code == 200
    assert (await submit(client, user, task, exam, answer)).status_code == 200
    assert await counts(db_session) == (2, 2, 2)


async def test_failed_commit_rolls_back_attempt_result_and_answers(client: AsyncClient, db_session: AsyncSession, monkeypatch):
    user = await register(client)
    task, exam, items = await create_number(db_session, 23, [["word"]])
    async def fail_commit():
        raise RuntimeError("simulated commit failure")
    monkeypatch.setattr(db_session, "commit", fail_commit)
    with pytest.raises(RuntimeError, match="simulated commit failure"):
        await submit(client, user, task, exam, [{"task_item_id": items[0].id, "answer": "word"}])
    assert await counts(db_session) == (0, 0, 0)


async def test_word_answer_accepts_typographic_apostrophe(client, db_session):
    user = await register(client, "answer-normalization@example.com")
    task = Task(exam_part="written", task_type="grammar_20_28", instruction="Write")
    db_session.add(task)
    await db_session.flush()
    exam = ExamTask(task_id=task.id, exam_number=28)
    db_session.add(exam)
    await db_session.flush()
    item = TaskItem(task_id=task.id, exam_task_id=exam.id, exam_number=28, position=1,
                    prompt="It ___ work.", correct_answers=["does not", "doesn't"])
    db_session.add(item)
    await db_session.commit()
    response = await client.post("/answer_task/answer", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": exam.id,
        "answers": [{"task_item_id": item.id, "answer": "doesn’t"}],
    })
    assert response.status_code == 200
    assert response.json()["total_score"] == 1
