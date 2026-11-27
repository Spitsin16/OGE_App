import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import Task, TaskItem, TaskMaterial, TaskOption

pytestmark = pytest.mark.anyio


async def auth_headers(client: AsyncClient) -> dict[str, str]:
    response = await client.post(
        "/auth/register",
        json={"email": "task-coverage@example.com", "password": "strong-password"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.mark.parametrize(
    ("task_type", "exam_part", "item_count", "option_count", "material_type"),
    [
        ("listening_1_4", "written", 4, 12, "audio"),
        ("listening_5", "written", 5, 6, "audio"),
        ("listening_6_11", "written", 6, 0, "audio"),
        ("reading_12", "written", 6, 7, None),
        ("reading_13_19", "written", 7, 3, "text"),
        ("grammar_20_28", "written", 9, 0, None),
        ("word_formation_29_34", "written", 6, 0, None),
        ("writing_35", "written", 1, 0, None),
        ("speaking_read_aloud", "oral", 1, 0, None),
        ("speaking_monologue", "oral", 1, 0, None),
        ("speaking_interview", "oral", 1, 0, "audio"),
    ],
)
async def test_task_response_for_each_type(
    client: AsyncClient,
    db_session: AsyncSession,
    task_type: str,
    exam_part: str,
    item_count: int,
    option_count: int,
    material_type: str | None,
) -> None:
    headers = await auth_headers(client)
    task = Task(task_type=task_type, exam_part=exam_part, instruction="Instruction")
    db_session.add(task)
    await db_session.flush()
    items = [
        TaskItem(
            task_id=task.id, exam_number=i, position=i,
            prompt=f"Prompt {i}", correct_answers=[f"secret-{i}"],
        )
        for i in range(item_count, 0, -1)
    ]
    db_session.add_all(items)
    if material_type:
        db_session.add(TaskMaterial(
            task_id=task.id,
            material_type=material_type,
            file_path="media/example.mp3" if material_type == "audio" else None,
            text_content="Reading text" if material_type == "text" else None,
        ))
    await db_session.flush()
    for i in range(option_count, 0, -1):
        db_session.add(TaskOption(task_id=task.id, position=i, text=f"Option {i}"))

    other_task = Task(task_type="other", exam_part="written", instruction="Other")
    db_session.add(other_task)
    await db_session.flush()
    db_session.add(TaskItem(task_id=other_task.id, exam_number=1, position=1, prompt="Other task"))
    await db_session.commit()

    response = await client.get(f"/get_task/tasks/{task.id}", headers=headers)
    assert response.status_code == 200
    body = response.json()
    assert body["task_type"] == task_type
    assert body["exam_part"] == exam_part
    assert [item["position"] for item in body["items"]] == list(range(1, item_count + 1))
    assert len(body["options"]) == option_count
    assert [option["position"] for option in body["options"]] == list(range(1, option_count + 1))
    assert len(body["materials"]) == (1 if material_type else 0)
    assert all("correct_answers" not in item for item in body["items"])
    assert "secret-" not in response.text

