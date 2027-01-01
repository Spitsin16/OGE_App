import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.models.task import ExamTask, Task, TaskItem
from backend.tests.access_helpers import grant_premium

pytestmark = pytest.mark.anyio


async def authorization_headers(
    client: AsyncClient, *, premium_db: AsyncSession | None = None,
) -> dict[str, str]:
    response = await client.post(
        "/auth/register",
        json={"email": "exam-search@example.com", "password": "strong-password"},
    )
    assert response.status_code == 201
    if premium_db is not None:
        await grant_premium(premium_db, response.json()["user"]["id"])
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def create_exam_task(
    db_session: AsyncSession,
    exam_part: str,
    exam_number: int,
) -> ExamTask:
    task = Task(exam_part=exam_part, task_type="test", instruction="Test instruction")
    db_session.add(task)
    await db_session.flush()
    exam_task = ExamTask(task_id=task.id, exam_number=exam_number)
    db_session.add(exam_task)
    await db_session.flush()
    db_session.add(TaskItem(
        task_id=task.id,
        exam_task_id=exam_task.id,
        exam_number=exam_number,
        position=1,
        prompt="Example question",
        correct_answers=["secret-answer"],
    ))
    return exam_task


async def test_search_filters_by_exam_part_and_number_and_returns_openable_ids(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await authorization_headers(client)
    written_first = await create_exam_task(db_session, "written", 2)
    written_second = await create_exam_task(db_session, "written", 2)
    oral = await create_exam_task(db_session, "oral", 2)
    other_number = await create_exam_task(db_session, "written", 3)
    await db_session.commit()

    response = await client.get("/get_task/tasks_by_exam_number/2/written", headers=headers)

    assert response.status_code == 200
    results = response.json()
    assert len(results) == 2
    assert {result["id"] for result in results} == {written_first.id, written_second.id}
    assert all(result["exam_number"] == 2 for result in results)
    assert oral.id not in {result["id"] for result in results}
    assert other_number.id not in {result["id"] for result in results}
    assert "secret-answer" not in response.text

    selected = results[0]
    detail = await client.get(
        "/get_task/one_number",
        params={"task_id": selected["task_id"], "exam_task_id": selected["id"]},
        headers=headers,
    )
    assert detail.status_code == 200
    assert detail.json()["id"] == selected["id"]
    assert detail.json()["items"][0]["prompt"] == "Example question"
    assert "secret-answer" not in detail.text


async def test_search_returns_oral_number_without_written_number(
    client: AsyncClient,
    db_session: AsyncSession,
) -> None:
    headers = await authorization_headers(client, premium_db=db_session)
    oral = await create_exam_task(db_session, "oral", 2)
    await create_exam_task(db_session, "written", 2)
    await db_session.commit()

    response = await client.get("/get_task/tasks_by_exam_number/2/oral", headers=headers)

    assert response.status_code == 200
    assert [result["id"] for result in response.json()] == [oral.id]


@pytest.mark.parametrize(
    ("part", "number"),
    [("written", 1), ("written", 35), ("oral", 1), ("oral", 3)],
)
async def test_valid_number_without_variants_returns_empty_list(
    client: AsyncClient, db_session: AsyncSession, part: str, number: int,
) -> None:
    headers = await authorization_headers(client, premium_db=db_session)
    response = await client.get(f"/get_task/tasks_by_exam_number/{number}/{part}", headers=headers)
    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    ("part", "number"),
    [("written", "0"), ("written", "36"), ("written", "-1"),
     ("oral", "0"), ("oral", "4"), ("unknown", "2"), ("written", "abc")],
)
async def test_invalid_exam_parameters_are_rejected(
    client: AsyncClient, part: str, number: str,
) -> None:
    headers = await authorization_headers(client)
    response = await client.get(f"/get_task/tasks_by_exam_number/{number}/{part}", headers=headers)
    assert response.status_code == 422


async def test_search_requires_authentication(client: AsyncClient) -> None:
    response = await client.get("/get_task/tasks_by_exam_number/23/written")
    assert response.status_code == 401
