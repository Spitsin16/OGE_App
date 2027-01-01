import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from backend.app.models.audit import Audit, AuditItem
from backend.app.models.interview_question import InterviewQuestion
from backend.app.models.oral_assessment import OralAssessment
from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial
from backend.app.models.task_attempt import TaskAttempt
from backend.app.scoring.profile_repository import calculate_knowledge_profile
from backend.tests.access_helpers import grant_premium
from backend.tests.test_speech_reading import wav_bytes
from backend.tests.test_training import headers, register

pytestmark = pytest.mark.anyio


async def make_task(db, number):
    task = Task(
        exam_part="oral",
        task_type="speaking_interview" if number == 2 else "speaking_monologue",
        instruction="Answer",
    )
    db.add(task)
    await db.flush()
    exam = ExamTask(task_id=task.id, exam_number=number)
    db.add(exam)
    await db.flush()
    db.add(
        TaskItem(
            task_id=task.id,
            exam_task_id=exam.id,
            exam_number=number,
            position=1,
            prompt="Task: talk about school.",
            correct_answers=None,
        )
    )
    if number == 2:
        db.add(
            TaskMaterial(
                task_id=task.id,
                material_type="audio",
                file_path="media/speaking/interview/example.mp3",
            )
        )
        for position in range(1, 7):
            db.add(
                InterviewQuestion(
                    exam_task_id=exam.id,
                    position=position,
                    text=f"Question {position}?",
                    verified=False,
                    source_info={"source": "test"},
                )
            )
    await db.commit()
    return task.id, exam.id


async def test_monologue_is_graded_and_k1_zero_overrides_other_scores(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-monologue-test@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 3)

    async def start(audio, audio_type="WAV"):
        return "operation-monologue"

    async def recognize(operation):
        return "completed", "I like my school."

    async def assess(prompt, schema):
        assert "I like my school." in prompt
        return json.dumps(
            {
                "k1": 0,
                "k1_explanation": "Тема не раскрыта",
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
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    job_id = response.json()["id"]
    other = await register(client, "oral-monologue-other@example.com")
    assert (
        await client.get(f"/ai/oral/assessments/{job_id}", headers=headers(other))
    ).status_code == 404
    result = await client.get(f"/ai/oral/assessments/{job_id}", headers=headers(user))
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["status"] == "completed" and body["is_final"] is False
    assert body["result"]["score"] == 0
    assert [body["result"][key] for key in ("k1", "k2", "k3")] == [0, 0, 0]
    assert await db_session.scalar(select(TaskAttempt.id)) is not None
    assert (
        await client.get(f"/ai/oral/assessments/{job_id}", headers=headers(user))
    ).json() == body


async def test_interview_uses_saved_questions_and_marks_skipped_answers_zero(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-interview-test@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)
    calls = []

    async def start(audio, audio_type="WAV"):
        calls.append(audio_type)
        return "operation-" + str(len(calls))

    async def recognize(operation):
        return "completed", "I like football."

    async def assess(prompt, schema):
        assert "Question 1?" in prompt and "I like football." in prompt
        return json.dumps(
            {
                "questions": [
                    {
                        "question": f"Question {i}?",
                        "score": 1,
                        "explanation": "Ответ полный.",
                    }
                    for i in range(1, 7)
                ]
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    assert calls == ["WAV"]
    before_poll = datetime.now(UTC)
    result = await client.get(
        f"/ai/oral/assessments/{response.json()['id']}", headers=headers(user)
    )
    assert result.status_code == 200, result.text
    checked = result.json()["result"]
    assert checked["score"] == 1 and checked["max_score"] == 6
    assert len(checked["questions"]) == 6
    assert checked["questions"][1]["score"] == 0
    assert checked["questions"][0]["question"] == "Question 1?"
    assert checked["questions_verified"] is False
    attempt = await db_session.scalar(select(TaskAttempt))
    assert attempt is not None and attempt.mode.value == "free_practice"

    historical = await calculate_knowledge_profile(
        db_session, user["user"]["id"], as_of=before_poll
    )
    assert historical.by_skill["speaking_2"].performance is None
    assert dict(historical.by_skill["speaking_2"].exclusions) == {"pending": 1}

    assert (await client.get(
        f"/ai/oral/assessments/{response.json()['id']}", headers=headers(user)
    )).json() == result.json()
    profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    interview = profile.by_skill["speaking_2"]
    assert interview.performance == 100 and interview.evidence_count == 1
    assert interview.measured_points == 1
    assert interview.effective_tasks == pytest.approx(1 / 6, abs=1e-6)

    other = await register(client, "interview-profile-other@example.com")
    other_profile = await calculate_knowledge_profile(
        db_session, other["user"]["id"], as_of=datetime.now(UTC)
    )
    assert other_profile.by_skill["speaking_2"].evidence_count == 0

    # The oral job has its own synthetic scoring ID; membership comes from
    # the real TaskAttempt linked by AuditItem, not mode or quota.
    job = await db_session.get(OralAssessment, response.json()["id"])
    completed = job.scoring_finished_at - timedelta(microseconds=1)
    audit = Audit(user_id=user["user"]["id"], set_number=1, status="completed",
                  started_at=job.created_at, ends_at=completed, completed_at=completed)
    db_session.add(audit)
    await db_session.flush()
    db_session.add(AuditItem(audit_id=audit.id, exam_part="oral", exam_number=2,
                              suggested_exam_task_id=exam, attempt_id=attempt.id))
    await db_session.commit()
    audit_profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    assert audit_profile.audit_completed_at == completed
    audit_skill = audit_profile.by_skill["speaking_2"]
    assert audit_skill.baseline_kind == "completed_audit"
    assert audit_skill.baseline_performance == 100
    assert audit_skill.baseline_effective_tasks == pytest.approx(1/6, abs=1e-6)
    assert not audit_skill.baseline_ready  # one position is not a diagnosis


async def test_bad_audio_and_empty_recognition_do_not_create_false_score(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-invalid-test@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 3)
    data = {"task_id": str(task), "exam_task_id": str(exam)}
    bad = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data=data,
        files={"answer_1": ("a.wav", b"bad", "audio/wav")},
    )
    assert bad.status_code == 400

    async def start(audio, audio_type="WAV"):
        return "empty-operation"

    async def recognize(operation):
        return "completed", ""

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data=data,
        files={"answer_1": ("a.wav", wav_bytes(), "audio/wav")},
    )
    result = await client.get(
        f"/ai/oral/assessments/{response.json()['id']}", headers=headers(user)
    )
    assert result.json()["status"] == "failed" and result.json()["result"] is None
    assert await db_session.scalar(select(OralAssessment.id)) is not None


async def test_invalid_ai_response_does_not_store_score(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-invalid-ai@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 3)

    async def start(audio, audio_type="WAV"):
        return "operation-invalid-ai"

    async def recognize(operation):
        return "completed", "I like my school."

    async def assess(prompt, schema):
        return '{"k1": 8}'

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assessment_id = response.json()["id"]
    result = await client.get(
        f"/ai/oral/assessments/{assessment_id}", headers=headers(user)
    )
    assert result.status_code == 502
    job = await db_session.get(OralAssessment, assessment_id)
    assert job.status == "pending" and job.evaluation is None


async def test_single_word_answer_is_not_credited_when_model_scores_it_one(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-one-word@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)
    calls = []

    async def start(audio, audio_type="WAV"):
        calls.append(audio_type)
        return "operation-" + str(len(calls))

    async def recognize(operation):
        return "completed", "English"

    async def assess(prompt, schema):
        return json.dumps(
            {
                "questions": [
                    {
                        "question": f"Question {i}?",
                        "score": 1,
                        "explanation": "Full answer",
                    }
                    for i in range(1, 7)
                ]
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    result = await client.get(
        f"/ai/oral/assessments/{response.json()['id']}", headers=headers(user)
    )
    assert result.status_code == 200
    assert result.json()["result"]["score"] == 0
    assert "одно слово" in result.json()["result"]["questions"][0]["explanation"]


async def test_missing_stored_interview_question_fails_before_speechkit(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-missing-question@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)
    question = await db_session.scalar(
        select(InterviewQuestion).where(
            InterviewQuestion.exam_task_id == exam, InterviewQuestion.position == 6
        )
    )
    await db_session.delete(question)
    await db_session.commit()

    async def fail(audio, audio_type="WAV"):
        raise AssertionError("SpeechKit should not be called")

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", fail
    )
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 400


async def test_changed_question_from_ai_does_not_save_mismatched_score(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-changed-question@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)

    async def start(audio, audio_type="WAV"):
        return "operation-question-change"

    async def recognize(operation):
        return "completed", "I like football"

    async def assess(prompt, schema):
        return json.dumps(
            {
                "questions": [
                    {
                        "question": f"Changed {i}?",
                        "score": 1,
                        "explanation": "Full answer",
                    }
                    for i in range(1, 7)
                ]
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assessment_id = response.json()["id"]
    result = await client.get(
        f"/ai/oral/assessments/{assessment_id}", headers=headers(user)
    )
    assert result.status_code == 502
    job = await db_session.get(OralAssessment, assessment_id)
    assert job.status == "pending" and job.evaluation is None


async def test_interview_refuses_questions_requiring_review(
    client, db_session, monkeypatch
):
    user = await register(client, "oral-review-required@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)
    question = await db_session.scalar(
        select(InterviewQuestion).where(
            InterviewQuestion.exam_task_id == exam, InterviewQuestion.position == 3
        )
    )
    question.source_info = {"requires_review": True}
    await db_session.commit()

    async def unexpected(*args, **kwargs):
        raise AssertionError("Recognition must not start for unreviewed questions")

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", unexpected
    )
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={"answer_1": ("answer.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 400, response.text


async def test_interview_retry_preserves_other_answers_and_training_result(
    client, db_session, monkeypatch
):
    from backend.app.models.task_attempt import ExamTaskResult
    from backend.tests.test_training import create_training

    user = await register(client, "oral-retry-training@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)
    training_response = await create_training(client, user, [exam])
    training = training_response.json()
    item_id = training["items"][0]["id"]
    calls = []
    recognized = []

    async def start(audio, audio_type="WAV"):
        calls.append(audio)
        return f"op-{len(calls)}"

    async def recognize(operation):
        recognized.append(operation)
        if operation == "op-2":
            return "completed", ""
        return "completed", "I like English."

    async def assess(prompt, schema):
        return json.dumps(
            {
                "questions": [
                    {
                        "question": f"Question {i}?",
                        "score": 1,
                        "explanation": "Full answer.",
                    }
                    for i in range(1, 7)
                ]
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={
            "task_id": str(task),
            "exam_task_id": str(exam),
            "training_item_id": str(item_id),
        },
        files={
            "answer_1": ("a.wav", wav_bytes(), "audio/wav"),
            "answer_2": ("b.wav", wav_bytes(), "audio/wav"),
        },
    )
    assert response.status_code == 202, response.text
    assessment = response.json()["id"]
    response = await client.get(
        f"/ai/oral/assessments/{assessment}", headers=headers(user)
    )
    assert response.json()["status"] == "needs_retry"
    assert response.json()["result"]["retry_positions"] == [2]
    assert response.json()["result"]["recognized_answers"]["0"] == "I like English."
    assert await db_session.scalar(select(TaskAttempt.id)) is None
    wrong = await client.post(
        f"/ai/oral/assessments/{assessment}/retry",
        headers=headers(user),
        files={"answer_1": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert wrong.status_code == 400
    other = await register(client, "oral-retry-other@example.com")
    forbidden = await client.post(
        f"/ai/oral/assessments/{assessment}/retry",
        headers=headers(other),
        files={"answer_2": ("b.wav", wav_bytes(), "audio/wav")},
    )
    assert forbidden.status_code == 404
    retry = await client.post(
        f"/ai/oral/assessments/{assessment}/retry",
        headers=headers(user),
        files={"answer_2": ("b.wav", wav_bytes(), "audio/wav")},
    )
    assert retry.status_code == 202, retry.text
    result = await client.get(
        f"/ai/oral/assessments/{assessment}", headers=headers(user)
    )
    assert result.status_code == 200, result.text
    assert result.json()["result"]["score"] == 2
    assert recognized.count("op-1") == 1
    attempt = await db_session.scalar(select(TaskAttempt))
    saved = await db_session.scalar(select(ExamTaskResult))
    assert (
        attempt.training_item_id == item_id
        and saved.score == 2
        and saved.max_score == 6
    )
    again = await client.get(
        f"/ai/oral/assessments/{assessment}", headers=headers(user)
    )
    assert again.json() == result.json()
    finish = await client.post(
        f"/training/finish_training/{training['id']}", headers=headers(user)
    )
    assert finish.status_code == 200
    summary = await client.get(
        f"/training/get_training_result/{training['id']}", headers=headers(user)
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["total_score"] == 2 and summary.json()["max_score"] == 6

    profile = await calculate_knowledge_profile(
        db_session, user["user"]["id"], as_of=datetime.now(UTC)
    )
    interview = profile.by_skill["speaking_2"]
    assert interview.evidence_count == 1 and interview.measured_points == 2
    assert interview.performance == 100


async def test_interview_caches_finished_transcripts_and_handles_rate_limit(
    client, db_session, monkeypatch
):
    import httpx

    user = await register(client, "oral-rate-limit@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 2)
    calls = []
    started = []

    async def start(audio, audio_type="WAV"):
        started.append(audio)
        return f"op-{len(started)}"

    async def recognize(operation):
        calls.append(operation)
        if operation == "op-2" and calls.count("op-2") == 1:
            request = httpx.Request("GET", "https://example.test")
            response = httpx.Response(429, request=request)
            raise httpx.HTTPStatusError(
                "rate limit", request=request, response=response
            )
        return "completed", "A complete answer."

    async def assess(prompt, schema):
        return json.dumps(
            {
                "questions": [
                    {
                        "question": f"Question {i}?",
                        "score": 1,
                        "explanation": "Full answer.",
                    }
                    for i in range(1, 7)
                ]
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={"task_id": str(task), "exam_task_id": str(exam)},
        files={
            "answer_1": ("a.wav", wav_bytes(), "audio/wav"),
            "answer_2": ("b.wav", wav_bytes(), "audio/wav"),
        },
    )
    assessment = response.json()["id"]
    first = await client.get(
        f"/ai/oral/assessments/{assessment}", headers=headers(user)
    )
    assert first.status_code == 200 and first.json()["status"] == "pending"
    second = await client.get(
        f"/ai/oral/assessments/{assessment}", headers=headers(user)
    )
    assert second.status_code == 200 and second.json()["status"] == "completed"
    assert calls.count("op-1") == 1 and calls.count("op-2") == 2


@pytest.mark.parametrize("uncertain", [False, True])
async def test_monologue_result_is_saved_and_counted_in_training(
    client, db_session, monkeypatch, uncertain
):
    from backend.app.models.task_attempt import ExamTaskResult
    from backend.tests.test_training import create_training

    user = await register(client, f"monologue-training-{uncertain}@example.com")
    await grant_premium(db_session, user["user"]["id"])
    task, exam = await make_task(db_session, 3)
    training = (await create_training(client, user, [exam])).json()
    item_id = training["items"][0]["id"]

    async def start(audio, audio_type="WAV"):
        return "training-monologue-operation"

    async def recognize(operation):
        return "completed", "I like my school."

    async def assess(prompt, schema):
        return json.dumps(
            {
                "k1": 1,
                "k1_explanation": "Partly answered",
                "introduction": "I like my school",
                "conclusion": "I like my school",
                "logic_errors": [],
                "language_errors": [
                    {
                        "original": "not in transcript",
                        "correction": "correct",
                        "explanation": "error",
                        "severity": "minor",
                    }
                ]
                if uncertain
                else [],
            }
        )

    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.start_recognition", start
    )
    monkeypatch.setattr(
        "backend.app.service.oral_assessment.speechkit.get_recognition", recognize
    )
    monkeypatch.setattr("backend.app.service.oral_assessment.ask_yandex", assess)
    response = await client.post(
        "/ai/oral/assessments",
        headers=headers(user),
        data={
            "task_id": str(task),
            "exam_task_id": str(exam),
            "training_item_id": str(item_id),
        },
        files={"answer_1": ("a.wav", wav_bytes(), "audio/wav")},
    )
    assert response.status_code == 202, response.text
    result_url = f"/ai/oral/assessments/{response.json()['id']}"
    result = await client.get(result_url, headers=headers(user))
    assert result.status_code == 200, result.text
    score = result.json()["result"]["score"]
    assert score == (None if uncertain else 5)
    assert (await client.get(result_url, headers=headers(user))).json() == result.json()
    attempt = await db_session.scalar(select(TaskAttempt))
    stored = await db_session.scalar(select(ExamTaskResult))
    assert (
        attempt.training_item_id == item_id
        and stored.score == score
        and stored.max_score == 7
    )
    assert (
        await client.post(
            f"/training/finish_training/{training['id']}", headers=headers(user)
        )
    ).status_code == 200
    summary = await client.get(
        f"/training/get_training_result/{training['id']}", headers=headers(user)
    )
    assert summary.status_code == 200, summary.text
    assert summary.json()["total_score"] == score and summary.json()["max_score"] == 7
    profile = await calculate_knowledge_profile(db_session, user["user"]["id"], as_of=datetime.now(UTC))
    monologue = profile.by_skill["speaking_3"]
    if uncertain:
        assert monologue.performance is None and monologue.evidence_count == 0
        assert dict(monologue.exclusions) == {"unreliable": 1}
    else:
        assert monologue.performance == pytest.approx(100 * 5 / 7, abs=0.0001)
        assert monologue.measured_points == 7 and monologue.evidence_count == 1
