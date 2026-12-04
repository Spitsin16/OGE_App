from pathlib import Path

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial, TaskOption

pytestmark = pytest.mark.anyio


async def authorization_headers(client: AsyncClient) -> dict[str, str]:
    response = await client.post(
        "/auth/register",
        json={"email": "tasks-student@example.com", "password": "strong-password"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def create_task(db_session: AsyncSession) -> Task:
    task = Task(
        exam_part="written",
        task_type="listening_1_4",
        instruction="Listen and choose an answer.",
    )
    db_session.add(task)
    await db_session.flush()
    return task


async def test_get_task_returns_materials_items_and_options_without_answers(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    headers = await authorization_headers(client)
    task = await create_task(db_session)
    second = ExamTask(task_id=task.id, exam_number=2)
    first = ExamTask(task_id=task.id, exam_number=1)
    db_session.add_all([second, first])
    await db_session.flush()
    item = TaskItem(
        task_id=task.id, exam_task_id=first.id, exam_number=1, position=1,
        prompt="What is the answer?", correct_answers=["2"],
    )
    material = TaskMaterial(task_id=task.id, material_type="audio", file_path="media/test.mp3")
    db_session.add_all([item, material])
    await db_session.flush()
    db_session.add(TaskOption(task_id=task.id, task_item_id=item.id, position=1, text="First"))
    await db_session.commit()

    response = await client.get(f"/get_task/tasks/{task.id}", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == task.id
    assert body["exam_task_ids"] == [first.id, second.id]
    assert body["materials"][0]["id"] == material.id
    assert body["items"][0]["prompt"] == "What is the answer?"
    assert "correct_answers" not in body["items"][0]
    assert body["options"][0]["task_item_id"] == item.id
    assert body["options"][0]["text"] == "First"


@pytest.mark.parametrize("path", ["/get_task/tasks/1", "/get_task/audio/1"])
async def test_task_endpoints_require_authentication(client: AsyncClient, path: str) -> None:
    response = await client.get(path)
    assert response.status_code == 401


async def test_get_missing_task_returns_404(client: AsyncClient) -> None:
    headers = await authorization_headers(client)
    response = await client.get("/get_task/tasks/999999999", headers=headers)
    assert response.status_code == 404


async def test_get_audio_returns_file(
    client: AsyncClient, db_session: AsyncSession, tmp_path: Path, monkeypatch,
) -> None:
    headers = await authorization_headers(client)
    task = await create_task(db_session)
    media_dir = tmp_path / "media"
    media_dir.mkdir()
    audio = b"test audio content"
    (media_dir / "test.mp3").write_bytes(audio)
    service_file = tmp_path / "backend" / "app" / "service" / "tasks.py"
    monkeypatch.setattr("backend.app.service.tasks.Path", lambda _: service_file)
    material = TaskMaterial(task_id=task.id, material_type="audio", file_path="media/test.mp3")
    db_session.add(material)
    await db_session.commit()

    response = await client.get(f"/get_task/audio/{material.id}", headers=headers)

    assert response.status_code == 200
    assert response.headers["content-type"] == "audio/mpeg"
    assert response.content == audio


@pytest.mark.parametrize(
    ("material_type", "file_path"),
    [("text", None), ("audio", None), ("audio", "media/missing-test-file.mp3"),
     ("audio", "../outside.mp3")],
)
async def test_get_audio_rejects_invalid_material(
    client: AsyncClient, db_session: AsyncSession,
    material_type: str, file_path: str | None,
) -> None:
    headers = await authorization_headers(client)
    task = await create_task(db_session)
    material = TaskMaterial(task_id=task.id, material_type=material_type, file_path=file_path)
    db_session.add(material)
    await db_session.commit()

    response = await client.get(f"/get_task/audio/{material.id}", headers=headers)
    assert response.status_code == 404


async def test_get_missing_audio_material_returns_404(client: AsyncClient) -> None:
    headers = await authorization_headers(client)
    response = await client.get("/get_task/audio/999999999", headers=headers)
    assert response.status_code == 404
