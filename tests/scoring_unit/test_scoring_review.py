from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from backend.app.scoring import (
    AttemptEvidence,
    DiagnosticSignal,
    MasteryStatus,
    Position,
    Status,
    calculate_profile,
)
from backend.app.scoring.ai_adapter import oral_evidence


START = datetime(2026, 9, 1, 12, tzinfo=UTC)
SKILL = "grammar_20_28"


def answer(attempt_id, score, *, day=0, group=None, number=23):
    at = START + timedelta(days=day)
    return AttemptEvidence(
        user_id=1,
        attempt_id=attempt_id,
        task_id=attempt_id,
        exam_number=number,
        task_type=SKILL,
        content_key=f"item:{attempt_id}",
        group_key=group or f"stimulus:{attempt_id}",
        submitted_at=at,
        received_at=at,
        positions=(Position(1, score),),
    )


def score(events, *, day=0, skill=SKILL):
    return calculate_profile(
        1, events, as_of=START + timedelta(days=day)
    ).by_skill[skill]


@pytest.mark.parametrize("points", [0, 1])
def test_one_answer_audit_keeps_other_types_unassessed(points):
    profile = calculate_profile(1, [answer(1, points)], as_of=START)
    assert profile.by_skill[SKILL].performance == points * 100
    assert profile.by_skill[SKILL].confidence == pytest.approx(8.3333)
    assert profile.by_skill[SKILL].mastery_status is MasteryStatus.INSUFFICIENT_EVIDENCE
    assert sum(skill.performance is not None for skill in profile.skills) == 1


def test_best_case_two_audit_passages_cannot_confirm_mastery():
    rows = [
        answer(i + 1, 1, group=f"passage:{i // 9}", number=20 + i % 9)
        for i in range(18)
    ]
    result = score(rows)
    assert result.performance == 100
    assert result.effective_tasks == 4
    assert result.distinct_groups == 2
    assert result.confidence == pytest.approx(22.2222)
    assert not result.sufficient_evidence


def test_90_day_timeline_preserves_last_performance_without_new_evidence():
    rows = [answer(i + 1, 1, day=i // 3) for i in range(24)]
    trained = score(rows, day=7)
    stale = score(rows, day=90)
    assert trained.mastery_status is MasteryStatus.CONFIRMED
    assert stale.mastery_status is MasteryStatus.INSUFFICIENT_EVIDENCE
    assert stale.performance == trained.performance == 100
    assert stale.confidence < trained.confidence


def test_late_ai_correction_uses_availability_and_replaces_score_once():
    letter = replace(
        answer(1, 0), task_type="writing_35", exam_number=35, positions=(),
        status=Status.PENDING,
    )
    graded = replace(
        letter, status=Status.GRADED, criteria=(3, 2, 3, 2), revision=2,
        received_at=START + timedelta(days=2),
    )
    corrected = replace(
        graded, criteria=(1, 2, 3, 2), revision=3,
        received_at=START + timedelta(days=3),
    )
    rows = [corrected, letter, graded, graded]
    assert score(rows, day=1, skill="writing_35").performance is None
    assert score(rows, day=2, skill="writing_35").performance == 100
    latest = score(rows, day=3, skill="writing_35")
    assert latest.performance == 80
    assert latest.evidence_count == 1
    assert latest.last_evidence_at == START


def test_one_wrong_answer_calls_for_confirmation_before_deficit_label():
    assert score([answer(1, 0)]).signal is DiagnosticSignal.COLLECT_EVIDENCE


def test_new_wrong_answer_cannot_raise_reported_performance():
    specs = [
        (89, "A", 0), (89, "B", 0), (0, "C", 0),
        (89, "B", 0), (89, "C", 1), (89, "C", 1),
    ]
    rows = [
        answer(i, points, day=day, group=group, number=19 + i)
        for i, (day, group, points) in enumerate(specs, start=1)
    ]
    new = answer(7, 0, day=90, group="B", number=26)
    before = score(rows, day=90)
    after = score([*rows, new], day=90)
    assert after.performance <= before.performance, (before.performance, after.performance)


@pytest.mark.xfail(strict=True, reason="graded partial rubric is rejected for nonzero K1")
def test_monologue_can_keep_measured_content_when_language_is_unreliable():
    monologue = replace(
        answer(1, 0), task_type="speaking_3", exam_number=3, positions=(),
        criteria=(2, 1, None),
    )
    assert monologue.measured_score == 3
    assert monologue.measured_max == 5


@pytest.mark.parametrize(
    ("backend_type", "number"),
    [
        ("speaking_read_aloud", 1),
        ("speaking_interview", 2),
        ("speaking_monologue", 3),
    ],
)
def test_backend_oral_contract_translates_type_and_number(backend_type, number):
    job = SimpleNamespace(
        user_id=1,
        id=1,
        exam_number=number,
        created_at=START,
        scoring_finished_at=None,
        status="pending",
        training_item_id=None,
    )
    task = SimpleNamespace(id=1, exam_part="oral", task_type=backend_type)
    exam = SimpleNamespace(task_id=task.id, exam_number=number)
    evidence = oral_evidence(job, task, exam, None, None, None, as_of=START)
    assert evidence.task_type == f"speaking_{number}"
    assert evidence.exam_number == number + 35
    assert evidence.status is Status.PENDING
