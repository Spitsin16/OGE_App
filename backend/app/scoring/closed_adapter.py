"""Translate trusted, synchronously graded written answers into engine snapshots."""
from collections.abc import Iterable
from re import fullmatch

from .config import TASK_SPECS
from .evidence import AttemptEvidence, Position, Status

CLOSED_TASK_TYPES = frozenset(name for name, spec in TASK_SPECS.items() if not spec.ai)


class InvalidClosedEvidence(ValueError):
    """Stored records do not form a trustworthy closed-task result."""


def closed_attempt_evidence(
    *,
    user_id: int,
    attempt,
    result,
    task,
    exam_task,
    items: Iterable,
    answers: Iterable,
    content_source=None,
) -> AttemptEvidence:
    """Use stored grading, never answer text supplied by a client or a new grade.

    ORM rows are passed explicitly so that this adapter is also unit-testable
    without SQLAlchemy or database configuration.
    """
    def require(condition: bool, reason: str) -> None:
        if not condition:
            raise InvalidClosedEvidence(f"attempt {attempt.id}: {reason}")

    require(attempt.user_id == user_id, "user mismatch")
    require(result.attempt_id == attempt.id and result.exam_task_id == exam_task.id,
            "result does not belong to attempt/exam task")
    require(attempt.task_id == task.id == exam_task.task_id, "task mismatch")
    require(task.exam_part == "written" and task.task_type in CLOSED_TASK_TYPES,
            "not a closed written task")

    spec = TASK_SPECS[task.task_type]
    require(exam_task.exam_number in spec.numbers, "incompatible exam number")
    require(result.max_score == spec.max_score, "invalid official maximum")

    items = list(items)
    answers = list(answers)
    require(len(items) == spec.positions, "unexpected item count")
    require(all(i.task_id == task.id and i.exam_task_id == exam_task.id
                and i.exam_number == exam_task.exam_number for i in items),
            "item does not belong to exam task")
    require(all(type(i.position) is int for i in items), "invalid item position")
    require(len({i.id for i in items}) == len(items) and
            len({i.position for i in items}) == len(items), "duplicate item/position")

    require(all(a.exam_task_result_id == result.id for a in answers), "answer/result mismatch")
    by_item = {a.task_item_id: a for a in answers}
    require(len(by_item) == len(answers) and set(by_item) == {i.id for i in items},
            "missing, duplicate or unrelated answer")

    scored = []
    for local_position, item in enumerate(sorted(items, key=lambda x: x.position), 1):
        answer = by_item[item.id]
        require(answer.answer is None or isinstance(answer.answer, str), "invalid answer value")
        if answer.answer is None or not answer.answer.strip():
            require(answer.is_correct is None, "blank answer was graded")
            continue
        require(type(answer.is_correct) is bool, "substantive answer has no reliable grade")
        scored.append(Position(local_position, int(answer.is_correct)))

    require(type(result.score) is int and result.score == sum(p.score for p in scored),
            "stored total conflicts with position grades")

    if content_source is not None:
        require(content_source.task_id == task.id, "content source mismatch")
        sha = content_source.content_sha256
        require(isinstance(sha, str) and fullmatch(r"[0-9a-fA-F]{64}", sha) is not None,
                "invalid content hash")
        version = sha.lower()
        group = f"sha256:{version}"
        policy = "exact_group_hash"
    else:
        group = f"legacy-task:{task.id}"
        version = "legacy"
        policy = "legacy_db_id"

    return AttemptEvidence(
        user_id=user_id,
        attempt_id=attempt.id,
        task_id=task.id,
        exam_number=exam_task.exam_number,
        task_type=task.task_type,
        content_key=f"{group}:number:{exam_task.exam_number}",
        group_key=group,
        content_version=version,
        submitted_at=attempt.created_at,
        received_at=attempt.created_at,
        mode=attempt.mode,
        positions=tuple(scored),
        status=Status.GRADED if scored else Status.SKIPPED,
        substantive=bool(scored),
        metadata=(("identity_policy", policy), ("timestamp_policy", "closed_sync_created_at")),
    )
