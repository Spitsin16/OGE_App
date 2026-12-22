import json

import pytest
from sqlalchemy import func, select

from backend.app.models.audit import Audit, AuditItem, AuditSet, AuditSetItem
from backend.app.models.task import ExamTask, Task, TaskItem
from scripts.seed_audit_sets import (
    CATALOG,
    AuditSeedError,
    seed_audit_sets,
    task_signature,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
async def catalog(db_session):
    manifest = json.loads(CATALOG.read_text(encoding="utf-8"))
    for name, groups in manifest.items():
        for group_index, group in enumerate(groups, 1):
            task = Task(
                exam_part=group["exam_part"],
                task_type=group["task_type"],
                fipi_group_id=group["fipi_group_id"],
                instruction="Read the prompt",
            )
            db_session.add(task)
            await db_session.flush()
            prompt = f"Prompt {name} {group_index}"
            for position, number in enumerate(group["exam_numbers"], 1):
                exam = ExamTask(task_id=task.id, exam_number=number)
                db_session.add(exam)
                await db_session.flush()
                db_session.add(
                    TaskItem(
                        task_id=task.id,
                        exam_task_id=exam.id,
                        exam_number=number,
                        position=position,
                        prompt=prompt,
                    )
                )
            group["task_signature"] = task_signature(
                (number, prompt, None) for number in group["exam_numbers"]
            )
    await db_session.commit()
    return manifest


async def test_seed_sets_are_idempotent_and_support_registration(
    client, db_session, catalog
):
    with pytest.raises(AuditSeedError, match="Missing audit sets"):
        await seed_audit_sets(db_session, catalog, apply=False)

    assert await seed_audit_sets(db_session, catalog, apply=True) == 3
    await db_session.commit()
    assert await seed_audit_sets(db_session, catalog, apply=True) == 0
    await db_session.commit()
    assert await seed_audit_sets(db_session, catalog, apply=False) == 0
    assert await db_session.scalar(select(func.count(AuditSet.id))) == 3
    assert await db_session.scalar(select(func.count(AuditSetItem.id))) == 216

    response = await client.post(
        "/auth/register",
        json={
            "email": "audit-seed@example.com",
            "password": "strong-password",
        },
    )
    assert response.status_code == 201, response.text
    user_id = response.json()["user"]["id"]
    audit = await db_session.scalar(select(Audit).where(Audit.user_id == user_id))
    assert (
        await db_session.scalar(
            select(func.count(AuditItem.id)).where(AuditItem.audit_id == audit.id)
        )
        == 72
    )


async def test_seed_rejects_missing_bank_group_before_writing(db_session, catalog):
    catalog["C"][-1]["task_signature"] = "missing"
    with pytest.raises(AuditSeedError, match="Set C.*missing task"):
        await seed_audit_sets(db_session, catalog, apply=True)
    assert await db_session.scalar(select(func.count(AuditSet.id))) == 0


async def test_seed_does_not_replace_an_existing_set(db_session, catalog):
    db_session.add(AuditSet(id=2, name="Existing set"))
    await db_session.commit()
    with pytest.raises(AuditSeedError, match="Set B already exists"):
        await seed_audit_sets(db_session, catalog, apply=True)
    assert list((await db_session.scalars(select(AuditSet.id))).all()) == [2]
    assert await db_session.scalar(select(func.count(AuditSetItem.id))) == 0
