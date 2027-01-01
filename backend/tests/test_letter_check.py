import json
from datetime import UTC, datetime

import pytest
from sqlalchemy import func, select

from backend.app.models.task import ExamTask, Task, TaskItem
from backend.app.models.task_attempt import (
    ExamTaskResult,
    LetterEvaluation,
    TaskAttempt,
    TaskItemAnswer,
)
from backend.app.scoring.profile_repository import calculate_knowledge_profile
from backend.tests.access_helpers import grant_premium
from backend.tests.test_training import create_training, headers, register

pytestmark = pytest.mark.anyio


async def make_letter(db):
    task = Task(exam_part="written", task_type="writing_35", instruction="Write an email")
    db.add(task)
    await db.flush()
    exam = ExamTask(task_id=task.id, exam_number=35)
    db.add(exam)
    await db.flush()
    item = TaskItem(task_id=task.id, exam_task_id=exam.id, exam_number=35,
                    position=1, prompt="From Ann: How are you? Why? What next?", correct_answers=None)
    db.add(item)
    await db.commit()
    return task, exam, item


async def test_letter_saves_result_and_original_answer(client, db_session, monkeypatch):
    user = await register(client, "letter-free@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, item = await make_letter(db_session)
    item_id = item.id
    seen = []
    async def fake_ai(prompt, schema):
        seen.append((prompt, schema))
        return json.dumps({"k1": 3, "k2": 2, "k3": 2, "k4": 2, "feedback": ["Проверь грамматику"]})
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fake_ai)
    letter = " ".join(["hello"] * 95)
    response = await client.post("/ai/letters/check", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": exam.id, "letter_text": letter,
    })
    assert response.status_code == 200, response.text
    body = response.json()
    assert (body["total_score"], body["max_score"], body["word_count"]) == (9, 10, 95)
    assert "How are you?" in seen[0][0]
    attempt = await db_session.get(TaskAttempt, body["attempt_id"])
    assert attempt.mode.value == "free_practice"
    result = await db_session.get(ExamTaskResult, body["exam_task_result_id"])
    evaluation = await db_session.scalar(select(LetterEvaluation))
    answer = await db_session.scalar(select(TaskItemAnswer))
    assert (result.score, evaluation.k3, evaluation.feedback) == (9, 2, ["Проверь грамматику"])
    assert (answer.task_item_id, answer.answer, answer.is_correct) == (item_id, letter, None)
    saved = await client.get(f"/ai/letters/results/{body['exam_task_result_id']}", headers=headers(user))
    assert saved.status_code == 200
    assert saved.json() == body
    profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    assert profile.by_skill["writing_35"].performance == 90
    assert profile.by_skill["writing_35"].measured_points == 10
    other = await register(client, "letter-other@example.com")
    assert (await client.get(f"/ai/letters/results/{body['exam_task_result_id']}", headers=headers(other))).status_code == 404


async def test_short_letter_no_ai_but_saved(client, db_session, monkeypatch):
    user = await register(client, "letter-short@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, _ = await make_letter(db_session)
    async def fail(*args):
        raise AssertionError("AI must not be called")
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fail)
    response = await client.post("/ai/letters/check", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": exam.id, "letter_text": "Hello!",
    })
    assert response.status_code == 200
    assert response.json()["total_score"] == 0
    assert await db_session.scalar(select(func.count(LetterEvaluation.id))) == 1
    profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    letter = profile.by_skill["writing_35"]
    assert letter.performance is None and letter.evidence_count == 0
    assert dict(letter.exclusions) == {"unreliable": 1}


async def test_letter_in_training_and_duplicate(client, db_session, monkeypatch):
    user = await register(client, "letter-training@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, _ = await make_letter(db_session)
    training = (await create_training(client, user, [exam.id])).json()
    item_id = training["items"][0]["id"]
    async def fake_ai(*args):
        return json.dumps({"k1": 0, "k2": 2, "k3": 3, "k4": 2, "feedback": []})
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fake_ai)
    payload = {"task_id": task.id, "exam_task_id": exam.id,
               "training_item_id": item_id, "letter_text": " ".join(["word"] * 95)}
    response = await client.post("/ai/letters/check", headers=headers(user), json=payload)
    assert response.status_code == 200
    assert response.json()["total_score"] == 0
    assert [response.json()[k] for k in ("k1", "k2", "k3", "k4")] == [0, 0, 0, 0]
    profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    letter = profile.by_skill["writing_35"]
    assert letter.performance == 0 and letter.evidence_count == 1
    assert letter.measured_points == 3 and letter.effective_tasks == pytest.approx(0.3)
    assert (await client.post("/ai/letters/check", headers=headers(user), json=payload)).status_code == 409
    assert (await client.post(f"/training/finish_training/{training['id']}", headers=headers(user))).status_code == 200
    result = await client.get(f"/training/get_training_result/{training['id']}", headers=headers(user))
    assert result.status_code == 200
    assert (result.json()["total_score"], result.json()["max_score"], result.json()["completed_tasks"]) == (0, 10, 1)


async def test_invalid_ai_response_is_not_saved(client, db_session, monkeypatch):
    user = await register(client, "letter-error@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, _ = await make_letter(db_session)
    async def fake_ai(*args):
        return '{"k1": 5}'
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fake_ai)
    response = await client.post("/ai/letters/check", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": exam.id, "letter_text": " ".join(["word"] * 95),
    })
    assert response.status_code == 502
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0


async def test_training_item_must_belong_to_user(client, db_session, monkeypatch):
    owner = await register(client, "letter-owner@example.com")
    await grant_premium(db_session, owner["user"]["id"])
    stranger = await register(client, "letter-stranger@example.com")
    task, exam, _ = await make_letter(db_session)
    training = (await create_training(client, owner, [exam.id])).json()
    async def fail(*args):
        raise AssertionError("AI must not be called for a stranger")
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fail)
    response = await client.post("/ai/letters/check", headers=headers(stranger), json={
        "task_id": task.id, "exam_task_id": exam.id,
        "training_item_id": training["items"][0]["id"],
        "letter_text": " ".join(["word"] * 95),
    })
    assert response.status_code == 400
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 0


async def test_overlong_letter_sends_only_first_120_words(client, db_session, monkeypatch):
    user = await register(client, "letter-long@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, _ = await make_letter(db_session)
    words = [f"word{i}" for i in range(140)]
    letter = " ".join(words)
    async def fake_ai(prompt, schema):
        assert "word119" in prompt
        assert "word120" not in prompt
        return json.dumps({"k1": 3, "k2": 2, "k3": 3, "k4": 2, "feedback": []})
    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", fake_ai)
    response = await client.post("/ai/letters/check", headers=headers(user), json={
        "task_id": task.id, "exam_task_id": exam.id, "letter_text": letter,
    })
    assert response.status_code == 200
    assert response.json()["word_count"] == 140
    answer = await db_session.scalar(select(TaskItemAnswer))
    assert answer.answer == letter


async def test_training_waits_for_the_letter_result(client, db_session, monkeypatch):
    import asyncio

    from backend.app.exceptions.exception_classes import TrainingCheckPendingError
    from backend.app.service.ai_check import AiService
    from backend.app.service.training import TrainingService
    from backend.tests.conftest import TestSessionLocal

    user = await register(client, "letter-finish-race@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam, _ = await make_letter(db_session)
    task_id, exam_id, user_id = task.id, exam.id, user["user"]["id"]
    training = (await create_training(client, user, [exam_id])).json()
    entered, finish_ai = asyncio.Event(), asyncio.Event()

    async def delayed_ai(*args):
        entered.set()
        await finish_ai.wait()
        return json.dumps({"k1": 3, "k2": 2, "k3": 3, "k4": 2, "feedback": []})

    monkeypatch.setattr("backend.app.service.ai_check.ask_yandex", delayed_ai)
    async with TestSessionLocal() as answer_db, TestSessionLocal() as finish_db:
        answering = asyncio.create_task(AiService(answer_db).check_letter(
            user_id, task_id, exam_id, " ".join(["word"] * 95), training["items"][0]["id"]
        ))
        service = TrainingService(finish_db)
        try:
            await asyncio.wait_for(entered.wait(), 5)
            with pytest.raises(TrainingCheckPendingError):
                await asyncio.wait_for(service.finish_training(training["id"], user_id), 5)
        finally:
            finish_ai.set()
            result = await asyncio.wait_for(answering, 5)
        assert result.total_score == 10
        await service.finish_training(training["id"], user_id)
        summary = await service.get_training_result(training["id"], user_id)
        assert summary["total_score"] == 10 and summary["completed_tasks"] == 1
    assert await db_session.scalar(select(func.count(TaskAttempt.id))) == 1
