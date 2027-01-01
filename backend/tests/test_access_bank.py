from datetime import UTC, datetime

import pytest
from sqlalchemy import select

from backend.app.models.ai_check import AiCheckReservation
from backend.app.models.audit import Audit
from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial
from backend.app.models.training import Training, TrainingItem
from backend.tests.access_helpers import grant_premium
from backend.tests.test_registration_audit import seed_audit_sets
from backend.tests.test_training import create_training, headers, make_tasks, register

pytestmark = pytest.mark.anyio


async def finish_audit(db, user):
    audit = await db.scalar(select(Audit).where(Audit.user_id == user["user"]["id"]))
    audit.status = "completed"
    audit.completed_at = datetime.now(UTC)
    await db.commit()


async def make_number(db, part, number, task_type):
    task = Task(exam_part=part, task_type=task_type, instruction="Bank instruction")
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
            prompt="Bank question",
            correct_answers=["bank-secret"],
        )
    )
    await db.commit()
    return exam


def bank_paths(part, exam):
    return (
        f"/get_task/tasks_by_exam_number/{exam.exam_number}/{part}",
        f"/get_task/tasks/{exam.task_id}",
        f"/get_task/one_number?task_id={exam.task_id}&exam_task_id={exam.id}",
    )


@pytest.mark.parametrize(
    ("part", "number", "task_type"),
    [
        ("written", 35, "writing_35"),
        ("oral", 1, "speaking_read_aloud"),
        ("oral", 2, "speaking_interview"),
        ("oral", 3, "speaking_monologue"),
    ],
)
async def test_ai_bank_and_manual_training_follow_current_access(
    client,
    db_session,
    part,
    number,
    task_type,
):
    await seed_audit_sets(db_session)
    user = await register(client, "bank-access@example.com")
    auth = headers(user)
    exam = await make_number(db_session, part, number, task_type)
    _, _, first, *_ = await make_tasks(db_session)
    ids = [first.id, exam.id]
    paths = bank_paths(part, exam)

    for path in paths:
        response = await client.get(path, headers=auth)
        assert response.status_code == 200
        assert "bank-secret" not in response.text
    assert (await create_training(client, user, ids)).status_code == 200
    assert await db_session.scalar(select(AiCheckReservation)) is None

    audit_id = await db_session.scalar(
        select(Audit.id).where(Audit.user_id == user["user"]["id"])
    )
    db_session.add(
        AiCheckReservation(
            audit_id=audit_id,
            exam_part=part,
            exam_number=number,
            status="used",
        )
    )
    await db_session.commit()
    assert (await client.get(paths[2], headers=auth)).status_code == 200

    await finish_audit(db_session, user)
    for path in paths:
        response = await client.get(path, headers=auth)
        assert response.status_code == 403
        assert "Bank instruction" not in response.text
    assert (await create_training(client, user, ids)).status_code == 403
    assert len((await db_session.scalars(select(Training))).all()) == 1
    assert len((await db_session.scalars(select(TrainingItem))).all()) == 2

    period = await grant_premium(db_session, user["user"]["id"])
    for path in paths:
        assert (await client.get(path, headers=auth)).status_code == 200
    created = await create_training(client, user, ids)
    assert created.status_code == 200
    training_id = created.json()["id"]
    period.revoked_at = datetime.now(UTC)
    await db_session.commit()
    assert (await client.get(paths[1], headers=auth)).status_code == 403
    assert (await create_training(client, user, ids)).status_code == 403
    finished = await client.post(
        f"/training/finish_training/{training_id}", headers=auth
    )
    assert finished.status_code == 200
    for endpoint in ("get_training_details", "get_training_result"):
        response = await client.get(f"/training/{endpoint}/{training_id}", headers=auth)
        assert response.status_code == 200
        assert response.json()["total_tasks"] == 2
        assert "Bank question" not in response.text


async def test_free_bank_has_no_three_task_limit_and_hides_keys(client, db_session):
    await seed_audit_sets(db_session)
    user = await register(client, "free-bank@example.com")
    await finish_audit(db_session, user)
    auth = headers(user)
    ids = []
    for number in (29, 30, 31, 32, 33, 34):
        exam = await make_number(db_session, "written", number, "word_formation_29_34")
        if number == 34:
            db_session.add_all(
                [
                    TaskMaterial(
                        task_id=exam.task_id,
                        material_type=kind,
                        text_content="bank-secret",
                    )
                    for kind in ("answer_key", "explanation")
                ]
            )
            await db_session.commit()
        ids.append(exam.id)
        search, group, detail = [
            await client.get(path, headers=auth) for path in bank_paths("written", exam)
        ]
        for response in (search, group, detail):
            assert response.status_code == 200
            assert "bank-secret" not in response.text
            assert "explanation" not in response.text
        item = detail.json()["items"][0]
        checked = await client.post(
            "/answer_task/answer",
            headers=auth,
            json={
                "task_id": exam.task_id,
                "exam_task_id": exam.id,
                "answers": [{"task_item_id": item["id"], "answer": "wrong"}],
            },
        )
        assert checked.status_code == 200
        assert checked.json()["total_score"] == 0
        assert checked.json()["answers"][0]["correct_answers"] == ["bank-secret"]
        assert "explanation" not in checked.text
    created = await create_training(client, user, ids)
    assert created.status_code == 200
    assert [item["exam_task_id"] for item in created.json()["items"]] == ids


async def test_mixed_group_cannot_expose_shared_letter_materials(client, db_session):
    await seed_audit_sets(db_session)
    user = await register(client, "bank-mixed@example.com")
    await finish_audit(db_session, user)
    exam = await make_number(db_session, "written", 34, "word_formation_29_34")
    db_session.add(ExamTask(task_id=exam.task_id, exam_number=35))
    await db_session.commit()
    for path in bank_paths("written", exam)[1:]:
        assert (await client.get(path, headers=headers(user))).status_code == 403
    assert (await create_training(client, user, [exam.id])).status_code == 403


async def test_audio_uses_owning_task_access(client, db_session, tmp_path, monkeypatch):
    await seed_audit_sets(db_session)
    user = await register(client, "bank-audio@example.com")
    auth = headers(user)
    exam = await make_number(db_session, "oral", 2, "speaking_interview")
    material = TaskMaterial(
        task_id=exam.task_id, material_type="audio", file_path="media/test.mp3"
    )
    db_session.add(material)
    await db_session.commit()
    (tmp_path / "media").mkdir()
    (tmp_path / material.file_path).write_bytes(b"interview audio")
    service_file = tmp_path / "backend" / "app" / "service" / "tasks.py"
    monkeypatch.setattr("backend.app.service.tasks.Path", lambda _: service_file)
    path = f"/get_task/audio/{material.id}"
    assert (await client.get(path, headers=auth)).content == b"interview audio"
    await finish_audit(db_session, user)
    denied = await client.get(path, headers=auth)
    assert denied.status_code == 403
    assert b"interview audio" not in denied.content
    await grant_premium(db_session, user["user"]["id"])
    assert (await client.get(path, headers=auth)).content == b"interview audio"


async def test_key_check_cannot_grade_number_35_with_incorrect_task_type(
    client, db_session
):
    await seed_audit_sets(db_session)
    user = await register(client, "wrong-bank-type@example.com")
    await finish_audit(db_session, user)
    exam = await make_number(db_session, "written", 35, "word_formation_29_34")
    item_id = await db_session.scalar(
        select(TaskItem.id).where(TaskItem.exam_task_id == exam.id)
    )
    checked = await client.post(
        "/answer_task/answer",
        headers=headers(user),
        json={
            "task_id": exam.task_id,
            "exam_task_id": exam.id,
            "answers": [{"task_item_id": item_id, "answer": "wrong"}],
        },
    )
    assert checked.status_code == 400
    assert "bank-secret" not in checked.text
