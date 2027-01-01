from datetime import UTC, datetime, timedelta

import pytest

from backend.app.scoring.calculator import calculate_profile
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.evidence import AttemptEvidence, Position, Status
from backend.app.scoring.priority import DiagnosticSignal
from backend.app.service.adaptive_training import select_practice
from backend.app.service.practice import TaskGroup

NOW = datetime(2026, 12, 27, 16, tzinfo=UTC)
GRAMMAR = "grammar_20_28"
WORDS = "word_formation_29_34"


def group(key, kind=WORDS, minutes=6):
    numbers = TASK_SPECS[kind].numbers
    return TaskGroup(
        key, kind, tuple(100 * key + n for n in numbers), str(key), minutes
    )


def observation(item, *, age=0, status=Status.GRADED, score=0):
    at = NOW - timedelta(days=age)
    return AttemptEvidence(
        user_id=1,
        attempt_id=item.task_id,
        task_id=item.task_id,
        task_type=item.task_type,
        exam_number=TASK_SPECS[item.task_type].numbers[0],
        content_key=str(item.exam_task_ids[0]),
        group_key=item.content_key,
        submitted_at=at,
        received_at=at,
        status=status,
        substantive=status != Status.SKIPPED,
        positions=(Position(1, score),) if status == Status.GRADED else (),
    )


def pick(groups, minutes, history=()):
    profile = calculate_profile(1, history, as_of=NOW)
    return select_practice(groups, profile, history, set(), minutes=minutes, as_of=NOW)


def test_confirmed_weakness_beats_a_more_valuable_set_with_equal_recency():
    grammar = group(1, GRAMMAR, 9)
    words = group(2)
    history = (
        observation(group(3, GRAMMAR, 9), score=1),
        *(observation(group(i)) for i in range(4, 7)),
    )
    profile = calculate_profile(1, history, as_of=NOW)
    assert profile.by_skill[WORDS].signal == DiagnosticSignal.IMPROVE_SKILL
    assert profile.by_skill[GRAMMAR].signal == DiagnosticSignal.COLLECT_EVIDENCE
    assert pick([grammar, words], 9) == (grammar,)
    assert pick([grammar, words], 9, history) == (words,)


def test_fill_around_first_priority_without_splitting_or_greedy_waste():
    grammar = group(1, GRAMMAR, 9)
    long_reading = group(2, "reading_13_19", 10)
    words = group(3)
    matching = group(4, "reading_12", 6)
    assert pick([long_reading, words, matching, grammar], 21) == (
        grammar,
        words,
        matching,
    )


@pytest.mark.parametrize(
    "status,age,eligible",
    [
        (Status.GRADED, 6, False),
        (Status.GRADED, 7, True),
        (Status.PENDING, 20, False),
        (Status.SKIPPED, 1, True),
        (Status.TECHNICAL_FAILURE, 1, True),
        (Status.UNRELIABLE, 1, False),
        (Status.GRADED, -1, True),
    ],
)
def test_reuse_rules(status, age, eligible):
    words = group(1)
    history = (observation(words, age=age, status=status),)
    assert bool(pick([words], 6, history)) is eligible


def test_prefer_unseen_and_vary_formats_before_repeating_the_same_skill():
    first = group(1)
    seen = group(2)
    matching = group(3, "reading_12")
    assert pick([first, seen, matching], 12) == (first, matching)
    assert pick([first, seen], 6, (observation(first, age=7),)) == (seen,)


def test_all_time_budgets_are_bounded_and_independent_of_bank_order():
    groups = [
        group(i, kind, duration)
        for i, (kind, duration) in enumerate(
            [
                (GRAMMAR, 9),
                (WORDS, 6),
                ("reading_13_19", 10),
                ("speaking_1", 4),
                ("speaking_2", 6),
                ("speaking_3", 5),
                ("writing_35", 30),
            ]
            * 4,
            1,
        )
    ]
    groups.append(groups[0])
    for budget in range(1, 181):
        chosen = pick(groups, budget)
        assert bool(chosen) == (budget >= 4)
        assert sum(g.minutes for g in chosen) <= budget
        assert len({g.content_key for g in chosen}) == len(chosen)
        assert chosen == pick(list(reversed(groups)), budget)
        for group_ in chosen:
            assert group_ in groups
