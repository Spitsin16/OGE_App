import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial, TaskOption

pytestmark = pytest.mark.anyio


async def auth_headers(client: AsyncClient) -> dict[str, str]:
    response = await client.post(
        "/auth/register",
        json={"email": "one-number@example.com", "password": "strong-password"},
    )
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def test_returns_one_number_with_its_own_options_and_audio(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    headers = await auth_headers(client)
    group = Task(exam_part="written", task_type="listening_1_4", instruction="Listen")
    db_session.add(group)
    await db_session.flush()
    first = ExamTask(task_id=group.id, exam_number=1)
    second = ExamTask(task_id=group.id, exam_number=2)
    db_session.add_all([first, second])
    await db_session.flush()
    item1 = TaskItem(task_id=group.id, exam_task_id=first.id, exam_number=1,
                     position=1, prompt="First question", correct_answers=["1"])
    item2 = TaskItem(task_id=group.id, exam_task_id=second.id, exam_number=2,
                     position=2, prompt="Second question", correct_answers=["2"])
    db_session.add_all([item1, item2, TaskMaterial(task_id=group.id, material_type="audio", file_path="media/test.mp3")])
    await db_session.flush()
    db_session.add_all([
        TaskOption(task_id=group.id, task_item_id=item1.id, position=1, text="First option"),
        TaskOption(task_id=group.id, task_item_id=item2.id, position=1, text="Second option"),
    ])
    await db_session.commit()

    response = await client.get("/get_task/one_number", params={"task_id": group.id, "exam_task_id": second.id}, headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == second.id
    assert body["exam_number"] == 2
    assert body["instruction"] == "Listen"
    assert [item["id"] for item in body["items"]] == [item2.id]
    assert "correct_answers" not in body["items"][0]
    assert [option["text"] for option in body["options"]] == ["Second option"]
    assert body["materials"][0]["material_type"] == "audio"


@pytest.mark.parametrize(("task_type", "exam_number", "item_count", "option_count"), [
    ("listening_5", 5, 5, 6),
    ("reading_12", 12, 6, 7),
])
async def test_matching_number_returns_all_items_and_shared_options(
    client: AsyncClient, db_session: AsyncSession,
    task_type: str, exam_number: int, item_count: int, option_count: int,
) -> None:
    headers = await auth_headers(client)
    group = Task(exam_part="written", task_type=task_type, instruction="Match")
    db_session.add(group)
    await db_session.flush()
    number = ExamTask(task_id=group.id, exam_number=exam_number)
    db_session.add(number)
    await db_session.flush()
    for position in range(1, item_count + 1):
        db_session.add(TaskItem(task_id=group.id, exam_task_id=number.id,
                                exam_number=exam_number, position=position,
                                prompt=f"Item {position}", correct_answers=[str(position)]))
    for position in range(1, option_count + 1):
        db_session.add(TaskOption(task_id=group.id, task_item_id=None,
                                  position=position, text=f"Option {position}"))
    await db_session.commit()

    response = await client.get("/get_task/one_number", params={"task_id": group.id, "exam_task_id": number.id}, headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["exam_number"] == exam_number
    assert [item["position"] for item in body["items"]] == list(range(1, item_count + 1))
    assert all("correct_answers" not in item for item in body["items"])
    assert [option["position"] for option in body["options"]] == list(range(1, option_count + 1))
    assert all(option["task_item_id"] is None for option in body["options"])


async def test_word_answer_number_returns_no_options(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    headers = await auth_headers(client)
    group = Task(exam_part="written", task_type="grammar_20_28", instruction="Complete")
    db_session.add(group)
    await db_session.flush()
    number = ExamTask(task_id=group.id, exam_number=23)
    db_session.add(number)
    await db_session.flush()
    db_session.add(TaskItem(task_id=group.id, exam_task_id=number.id, exam_number=23,
                            position=4, prompt="I ... the job", source_word="LOSE", correct_answers=["lost"]))
    await db_session.commit()
    response = await client.get("/get_task/one_number", params={"task_id": group.id, "exam_task_id": number.id}, headers=headers)
    assert response.status_code == 200
    assert response.json()["items"][0]["source_word"] == "LOSE"
    assert response.json()["options"] == []
    assert response.json()["materials"] == []
    assert "correct_answers" not in response.json()["items"][0]


async def test_number_from_another_group_or_unknown_number_returns_404(
    client: AsyncClient, db_session: AsyncSession,
) -> None:
    headers = await auth_headers(client)
    first = Task(exam_part="written", task_type="first", instruction="First")
    second = Task(exam_part="written", task_type="second", instruction="Second")
    db_session.add_all([first, second])
    await db_session.flush()
    number = ExamTask(task_id=second.id, exam_number=2)
    db_session.add(number)
    await db_session.commit()
    for number_id in (number.id, 999999999):
        response = await client.get("/get_task/one_number", params={"task_id": first.id, "exam_task_id": number_id}, headers=headers)
        assert response.status_code == 404


async def test_get_one_number_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/get_task/one_number", params={"task_id": 1, "exam_task_id": 1})
    assert response.status_code == 401
