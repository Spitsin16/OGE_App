"""Install or verify the three audit sets against the imported task bank."""

import argparse
import asyncio
import json
from collections import Counter, defaultdict
from hashlib import sha256
from pathlib import Path, PurePosixPath
from unicodedata import normalize

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

import backend.app.models  # noqa: F401
from backend.app.database import SessionLocal, engine
from backend.app.models.audit import AuditSet, AuditSetItem
from backend.app.models.task import ExamTask, Task, TaskItem, TaskMaterial

CATALOG = Path(__file__).resolve().parents[1] / "backend/app/data/audit_sets.json"
SET_NAMES = {1: "A", 2: "B", 3: "C"}
EXPECTED = Counter({("written", number): 2 for number in range(1, 35)})
EXPECTED["written", 35] = 1
EXPECTED.update(("oral", number) for number in range(1, 4))


class AuditSeedError(ValueError):
    """The bank or stored audit sets do not match the catalog."""


def task_signature(items, audio_paths=()):
    def canonical(value):
        return " ".join(normalize("NFC", value or "").split())

    content = [
        [exam_number, canonical(prompt), canonical(source_word)]
        for exam_number, prompt, source_word in items
    ]
    filenames = sorted(PurePosixPath(path).name for path in audio_paths if path)
    return sha256(
        json.dumps([content, filenames], ensure_ascii=False).encode("utf-8")
    ).hexdigest()


async def resolve_catalog(db: AsyncSession, catalog: dict) -> dict[int, list[int]]:
    if set(catalog) != set(SET_NAMES.values()):
        raise AuditSeedError("The audit catalog must contain sets A, B and C.")

    types = {group["task_type"] for groups in catalog.values() for group in groups}
    tasks = (await db.scalars(select(Task).where(Task.task_type.in_(types)))).all()
    task_ids = [task.id for task in tasks]
    items_by_task = defaultdict(list)
    items = await db.execute(
        select(
            TaskItem.task_id,
            TaskItem.exam_number,
            TaskItem.prompt,
            TaskItem.source_word,
            TaskItem.exam_task_id,
        )
        .where(TaskItem.task_id.in_(task_ids))
        .order_by(TaskItem.task_id, TaskItem.position)
    )
    for task_id, number, prompt, source_word, exam_task_id in items:
        items_by_task[task_id].append((number, prompt, source_word, exam_task_id))

    exams_by_task = defaultdict(dict)
    exams = await db.execute(
        select(ExamTask.task_id, ExamTask.exam_number, ExamTask.id).where(
            ExamTask.task_id.in_(task_ids)
        )
    )
    for task_id, number, exam_id in exams:
        exams_by_task[task_id][number] = exam_id

    audio_by_task = defaultdict(list)
    audio = await db.execute(
        select(TaskMaterial.task_id, TaskMaterial.file_path).where(
            TaskMaterial.task_id.in_(task_ids), TaskMaterial.material_type == "audio"
        )
    )
    for task_id, path in audio:
        audio_by_task[task_id].append(path)

    matches = defaultdict(list)
    for task in tasks:
        signature = task_signature(
            (item[:3] for item in items_by_task[task.id]), audio_by_task[task.id]
        )
        key = (task.exam_part, task.task_type, task.fipi_group_id, signature)
        matches[key].append(task.id)

    resolved = {}
    seen = set()
    for set_id, name in SET_NAMES.items():
        counts = Counter()
        positions = []
        for position, group in enumerate(catalog[name], 1):
            part, task_type = group["exam_part"], group["task_type"]
            label = f"Set {name}, group {position} ({task_type})"
            key = (part, task_type, group["fipi_group_id"], group["task_signature"])
            candidates = matches.get(key, [])
            if len(candidates) != 1:
                reason = "missing task" if not candidates else "ambiguous task"
                raise AuditSeedError(f"{label}: {reason} in the imported bank.")

            (task_id,) = candidates
            numbers = group["exam_numbers"]
            exam_ids = exams_by_task[task_id]
            items = items_by_task[task_id]
            if (
                len(numbers) != len(exam_ids)
                or set(numbers) != set(exam_ids)
                or {item[0] for item in items} != set(numbers)
                or any(
                    exam_ids.get(number) != exam_id for number, _, _, exam_id in items
                )
            ):
                raise AuditSeedError(f"{label}: incorrect exam number or item linkage.")

            for number in numbers:
                exam_id = exam_ids[number]
                if exam_id in seen:
                    raise AuditSeedError(
                        f"{label}: exam task is repeated in the audit catalog."
                    )
                seen.add(exam_id)
                positions.append(exam_id)
                counts[part, number] += 1
        if counts != EXPECTED:
            raise AuditSeedError(f"Set {name}: incorrect distribution of exam numbers.")
        resolved[set_id] = positions
    return resolved


async def seed_audit_sets(db: AsyncSession, catalog: dict, *, apply: bool) -> int:
    if apply:
        # Serialize operator runs. The lock still allows registration reads.
        await db.execute(
            text("LOCK TABLE audit_sets, audit_set_items IN SHARE ROW EXCLUSIVE MODE")
        )

    resolved = await resolve_catalog(db, catalog)
    stored = {row.id: row.name for row in (await db.scalars(select(AuditSet))).all()}
    positions = defaultdict(list)
    rows = await db.execute(
        select(
            AuditSetItem.audit_set_id, AuditSetItem.position, AuditSetItem.exam_task_id
        ).order_by(AuditSetItem.audit_set_id, AuditSetItem.position)
    )
    for set_id, position, exam_id in rows:
        positions[set_id].append((position, exam_id))

    missing = []
    for set_id, exam_ids in resolved.items():
        name = f"Набор {SET_NAMES[set_id]}"
        if set_id not in stored:
            missing.append(set_id)
        elif stored[set_id] != name or positions[set_id] != list(
            enumerate(exam_ids, 1)
        ):
            raise AuditSeedError(
                f"Set {SET_NAMES[set_id]} already exists with different contents."
            )

    if missing and not apply:
        names = ", ".join(SET_NAMES[set_id] for set_id in missing)
        raise AuditSeedError(f"Missing audit sets: {names}. Run again with --apply.")

    if not missing:
        return 0

    db.add_all(
        [AuditSet(id=set_id, name=f"Набор {SET_NAMES[set_id]}") for set_id in missing]
    )
    await db.flush()
    db.add_all(
        [
            AuditSetItem(audit_set_id=set_id, position=position, exam_task_id=exam_id)
            for set_id in missing
            for position, exam_id in enumerate(resolved[set_id], 1)
        ]
    )
    await db.flush()
    return len(missing)


async def run(*, apply: bool) -> int:
    catalog = json.loads(CATALOG.read_text(encoding="utf-8"))
    try:
        async with SessionLocal.begin() as db:
            return await seed_audit_sets(db, catalog, apply=apply)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--check", action="store_true", help="Verify without changing the database."
    )
    mode.add_argument(
        "--apply", action="store_true", help="Install missing sets in one transaction."
    )
    args = parser.parse_args()
    try:
        installed = asyncio.run(run(apply=args.apply))
    except AuditSeedError as error:
        parser.exit(1, f"Audit sets: {error}\n")
    print(
        f"Audit sets: A, B and C verified. Installed: {installed}. Positions per set: 72."
    )


if __name__ == "__main__":
    main()
