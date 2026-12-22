"""Map stored AI results to evidence without changing their exam grades."""

from dataclasses import replace
from datetime import datetime

from .config import TASK_SPECS
from .content_identity import content_identity
from .evidence import AttemptEvidence, Position, Status

ORAL_TYPES = {
    "speaking_read_aloud": (1, "speaking_1"),
    "speaking_interview": (2, "speaking_2"),
    "speaking_monologue": (3, "speaking_3"),
}

# PostgreSQL BIGINT attempt IDs are below this range. Oral jobs have their own
# tables and can exist before a TaskAttempt, so each uses a stable scoring ID.
ORAL_ID_OFFSET = 1 << 63


class InvalidAiEvidence(ValueError):
    """Stored AI records disagree about which submitted answer was graded."""


def _check_result(*, user_id, task, exam, attempt, result, task_type):
    if (
        attempt is None
        or attempt.user_id != user_id
        or attempt.task_id != task.id
        or result.attempt_id != attempt.id
        or result.exam_task_id != exam.id
        or result.max_score != TASK_SPECS[task_type].max_score
    ):
        raise InvalidAiEvidence("AI result does not match the submission")


def letter_evidence(evaluation, attempt, result, task, exam, source) -> AttemptEvidence:
    if (
        task.exam_part != "written"
        or task.task_type != "writing_35"
        or exam.task_id != task.id
        or exam.exam_number != 35
    ):
        raise InvalidAiEvidence("Invalid letter task")
    _check_result(
        user_id=attempt.user_id,
        task=task,
        exam=exam,
        attempt=attempt,
        result=result,
        task_type=task.task_type,
    )
    scores = (evaluation.k1, evaluation.k2, evaluation.k3, evaluation.k4)
    if result.score != sum(scores) or (scores[0] == 0 and any(scores[1:])):
        raise InvalidAiEvidence("Letter score does not match stored criteria")

    basis = evaluation.scoring_basis
    if basis is None:
        basis = "legacy_unattributed" if scores[0] == 0 else "legacy_rubric"
    match basis:
        case "rubric" | "legacy_rubric":
            status = Status.GRADED
            criteria = scores if scores[0] else (0, None, None, None)
        case "empty":
            status, criteria = Status.SKIPPED, ()
        case "under_min_words" | "legacy_unattributed":
            status, criteria = Status.UNRELIABLE, ()
        case _:
            raise InvalidAiEvidence("Unknown letter scoring basis")
    if status is not Status.GRADED and result.score != 0:
        raise InvalidAiEvidence("Non-rubric letter must have an official score of zero")

    group, version, policy = content_identity(task.id, source)
    return AttemptEvidence(
        user_id=attempt.user_id,
        attempt_id=attempt.id,
        task_id=task.id,
        exam_number=35,
        task_type="writing_35",
        content_key=f"{group}:number:35",
        group_key=group,
        content_version=version,
        submitted_at=evaluation.submitted_at or attempt.created_at,
        received_at=attempt.created_at,
        mode=attempt.mode,
        status=status,
        substantive=status is not Status.SKIPPED,
        criteria=criteria,
        metadata=(("identity_policy", policy), ("measurement_basis", basis)),
    )


def oral_evidence(
    job, task, exam, source, result, attempt, *, as_of: datetime
) -> AttemptEvidence | None:
    binding = ORAL_TYPES.get(task.task_type)
    job_number = getattr(job, "exam_number", 1)
    if (
        task.exam_part != "oral"
        or binding is None
        or binding[0] != exam.exam_number
        or job_number != exam.exam_number
        or exam.task_id != task.id
    ):
        raise InvalidAiEvidence("Invalid oral task")

    number, task_type = binding
    finished_at = job.scoring_finished_at
    if finished_at is None and job.status in ("completed", "failed", "cancelled"):
        # Pre-integration jobs did not store their result link or its availability.
        return None

    group, version, policy = content_identity(task.id, source)
    base = AttemptEvidence(
        user_id=job.user_id,
        attempt_id=ORAL_ID_OFFSET + 2 * job.id + int(number == 1),
        task_id=task.id,
        exam_number=number,
        task_type=task_type,
        content_key=f"oral:{group}:number:{number}",
        group_key=f"oral:{group}",
        content_version=version,
        submitted_at=job.created_at,
        received_at=job.created_at,
        mode="training" if job.training_item_id is not None else "free_practice",
        status=Status.PENDING,
        metadata=(("identity_policy", policy),),
    )
    if finished_at is None or finished_at > as_of:
        return base

    evidence = replace(base, received_at=finished_at, revision=2)
    if job.status == "cancelled":
        return replace(evidence, status=Status.SKIPPED, substantive=False)
    if job.status == "failed":
        return replace(evidence, status=Status.TECHNICAL_FAILURE, substantive=False)
    if job.status != "completed" or result is None:
        raise InvalidAiEvidence("Finalized oral job has no linked result")

    _check_result(
        user_id=job.user_id,
        task=task,
        exam=exam,
        attempt=attempt,
        result=result,
        task_type=task_type,
    )
    if attempt.training_item_id != job.training_item_id:
        raise InvalidAiEvidence("Oral result does not match the training item")

    if number == 1:
        return replace(
            evidence,
            status=Status.UNRELIABLE,
            metadata=(*base.metadata, ("measurement_basis", "transcript_only")),
        )

    evaluation = job.evaluation
    if not isinstance(evaluation, dict) or evaluation.get("score") != result.score:
        raise InvalidAiEvidence("Oral score does not match the linked evaluation")

    if number == 2:
        questions = evaluation.get("questions")
        if (
            not isinstance(questions, list)
            or len(questions) != 6
            or len(job.operation_ids) != 6
        ):
            raise InvalidAiEvidence("Invalid interview positions")
        positions = tuple(
            Position(position, row["score"])
            for position, (operation, row) in enumerate(
                zip(job.operation_ids, questions), 1
            )
            if operation is not None and row["answer"].strip()
        )
        if not positions or result.score != sum(item.score for item in positions):
            raise InvalidAiEvidence(
                "Interview score does not match submitted positions"
            )
        return replace(
            evidence,
            status=Status.GRADED,
            positions=positions,
            metadata=(*base.metadata, ("measurement_basis", "interview_transcript")),
        )

    scores = tuple(evaluation[name] for name in ("k1", "k2", "k3"))
    evidence = replace(
        evidence,
        metadata=(
            *base.metadata,
            ("measurement_basis", "monologue_transcript_no_pronunciation"),
        ),
    )
    if scores[0] == 0:
        if result.score != 0:
            raise InvalidAiEvidence("Monologue content gate must produce zero")
        return replace(evidence, status=Status.GRADED, criteria=(0, None, None))
    if None in scores:
        return replace(evidence, status=Status.UNRELIABLE)
    if result.score != sum(scores):
        raise InvalidAiEvidence("Monologue score does not match stored criteria")
    return replace(evidence, status=Status.GRADED, criteria=scores)
