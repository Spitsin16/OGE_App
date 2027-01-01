from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import combinations
from random import Random

import pytest

from backend.app.planning import PreparationGoal, choose_groups, rank_groups, study_date
from backend.app.planning.policy import Candidate
from backend.app.scoring.calculator import calculate_profile
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.evidence import AttemptEvidence, Position, Status
from backend.app.scoring.priority import DiagnosticSignal
from backend.app.service.adaptive_training import select_practice
from backend.app.service.daily_plan import _build_plan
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


def test_select_complete_complementary_sets():
    grammar = group(1, GRAMMAR, 9)
    long_reading = group(2, "reading_13_19", 10)
    words = group(3)
    matching = group(4, "reading_12", 6)
    assert pick([long_reading, words, matching, grammar], 21) == (
        grammar,
        words,
        matching,
    )


def test_two_short_sets_can_outweigh_the_highest_priority_set():
    grammar = group(1, GRAMMAR, 9)
    words = group(2, WORDS, 5)
    matching = group(3, "reading_12", 5)
    assert pick([grammar, words, matching], 9) == (grammar,)
    assert pick([grammar, words, matching], 10) == (words, matching)


def test_large_gap_does_not_make_three_sets_better_than_two_and_a_new_skill():
    grammar = [group(i, GRAMMAR, 9) for i in (1, 2, 3)]
    words = group(4)
    options = [Candidate(item, 180_000, False) for item in grammar]
    options.append(Candidate(words, 30_000, False))
    assert choose_groups(options, 27) == (*grammar[:2], words)
    assert choose_groups(options[:3], 27) == tuple(grammar)


def test_compare_optimizer_with_exhaustive_search_on_small_banks():
    rng = Random(231)
    for _ in range(40):
        types = (GRAMMAR, WORDS, "speaking_2")
        bonus = {kind: rng.randint(0, 1000) for kind in types}
        candidates = []
        for i in range(8):
            kind = rng.choice(types)
            item = group(i + 1, kind, rng.randint(3, 10))
            candidates.append(
                Candidate(item, rng.randint(100, 999), False, bonus[kind])
            )
        candidates.sort(key=lambda c: -(c.value + c.coverage_bonus))

        def score(indices, candidates=candidates, bonus=bonus):
            counts = Counter()
            value = cost = 0
            for idx in indices:
                c = candidates[idx]
                kind = c.group.task_type
                counts[kind] += 1
                if TASK_SPECS[kind].ai and counts[kind] > 1:
                    return None
                value += max(1, c.value // counts[kind] ** 2)
                if counts[kind] == 1:
                    value += bonus[kind]
                cost += c.group.minutes
            return value, cost, tuple(-i for i in indices)

        options = [
            score(subset) for n in range(9) for subset in combinations(range(8), n)
        ]
        for budget in (1, 5, 10, 15, 20, 30, 60):
            best = max(item for item in options if item and item[1] <= budget)
            expected = tuple(candidates[-i].group for i in best[2])
            assert choose_groups(candidates, budget) == expected


def test_goal_and_remaining_days_change_selection_on_the_same_profile():
    reading = group(1, "reading_13_19", 10)
    words = group(2)
    profile = calculate_profile(1, (), as_of=NOW).by_skill
    snapshot = {
        kind: replace(
            profile[kind],
            performance=performance,
            signal=DiagnosticSignal.IMPROVE_SKILL,
            confidence=90,
            freshness=90,
            diagnostic_ready=True,
            stability=90,
        )
        for kind, performance in ((reading.task_type, 80), (WORDS, 60))
    }

    def select(grade, days):
        ranked = rank_groups(
            [words, reading],
            minutes=10,
            as_of=NOW,
            profile=snapshot,
            last_practiced={},
            seen_content={},
            goal=PreparationGoal(grade, days),
        )
        return choose_groups(ranked, 10)

    assert select(3, 180) == (reading,)
    assert select(5, 180) == (words,)
    assert select(5, 0) == (reading,)
    assert select(None, None) == select(4, -1)


def test_confirmed_letter_gap_can_outweigh_several_short_strong_formats():
    groups = [
        group(1, "writing_35", 30),
        group(2, "speaking_3", 5),
        group(3, "speaking_2", 6),
        group(4, GRAMMAR, 9),
        group(5, "reading_12", 6),
        group(6, "speaking_1", 4),
    ]
    profile = dict(calculate_profile(1, (), as_of=NOW).by_skill)
    for kind in ("speaking_3", "speaking_2", "reading_12", GRAMMAR):
        profile[kind] = replace(
            profile[kind],
            performance=93,
            confidence=98,
            freshness=67,
            diagnostic_ready=True,
            signal=DiagnosticSignal.REFRESH_EVIDENCE,
        )
    profile["writing_35"] = replace(
        profile["writing_35"],
        performance=7,
        confidence=50,
        freshness=68,
        diagnostic_ready=True,
        signal=DiagnosticSignal.REFRESH_EVIDENCE,
    )
    ranked = rank_groups(
        groups,
        minutes=30,
        as_of=NOW,
        profile=profile,
        last_practiced={k: NOW - timedelta(days=3) for k in profile},
        seen_content={},
        goal=PreparationGoal(4, 180),
    )
    assert choose_groups(ranked, 30) == (groups[0],)
    assert groups[0] not in choose_groups(ranked, 29)


@pytest.mark.parametrize(
    "change",
    [
        {"trend_pp": -20},
        {"stability": 20},
        {"repeated_errors": ("verb",)},
    ],
)
def test_risk_signals_can_break_an_otherwise_equal_choice(change):
    profile = calculate_profile(1, (), as_of=NOW).by_skill
    sample = replace(
        profile[WORDS],
        confidence=80,
        diagnostic_ready=True,
        freshness=95,
        performance=62,
        stability=95,
        signal=DiagnosticSignal.IMPROVE_SKILL,
    )
    target = group(2, "reading_12")
    ranked = rank_groups(
        [group(1), target],
        minutes=6,
        as_of=NOW,
        profile={
            WORDS: sample,
            "reading_12": replace(sample, skill="reading_12", **change),
        },
        last_practiced={},
        seen_content={},
        goal=PreparationGoal(),
    )
    assert choose_groups(ranked, 6) == (target,)


def test_study_days_ignore_holidays_bulk_submissions_and_provider_latency():
    assert study_date(NOW.replace(hour=21)) == (NOW + timedelta(days=1)).date()
    grammar, words = group(1, GRAMMAR, 9), group(2)
    same_day = tuple(observation(group(i, GRAMMAR), age=90) for i in range(3, 16))
    late = tuple(
        replace(result, received_at=NOW - timedelta(days=i))
        for i, result in enumerate(same_day)
    )
    spread = tuple(observation(group(i, GRAMMAR), age=i) for i in range(3, 16))
    # Hold the profile fixed to isolate the selection policy.
    profile = calculate_profile(1, (), as_of=NOW)
    for history, expected in ((same_day, grammar), (late, grammar), (spread, words)):
        assert select_practice(
            [grammar, words], profile, history, set(), minutes=9, as_of=NOW
        ) == (expected,)


def test_overdue_slow_set_can_displace_optional_error_review():
    slow = group(1, "listening_1_4", 14)
    new = group(2)
    old = [group(i) for i in range(3, 16)]
    history = tuple(observation(item, age=i) for i, item in enumerate(old, start=1))
    plan = _build_plan(1, 15, NOW, timedelta(days=7), history, [slow, new, *old])
    assert [s.kind for s in plan.steps] == ["practice"]
    assert plan.steps[0].groups == (slow,)


def test_short_daily_sessions_keep_all_formats_in_rotation_even_when_bank_runs_out():
    pool = [
        group(i, kind, duration)
        for i, (kind, duration) in enumerate(
            (
                ("listening_1_4", 9),
                ("listening_5", 10),
                ("listening_6_11", 8),
                ("reading_12", 6),
                ("reading_13_19", 10),
                (GRAMMAR, 9),
                (WORDS, 6),
            ),
            1,
        )
    ]
    history = []
    seen = {}
    for day in range(90):
        now = NOW + timedelta(days=day)
        plan = _build_plan(1, 15, now, timedelta(days=7), tuple(history), pool)
        assert 0 < plan.estimated_minutes <= 15
        assert any(step.kind == "practice" and step.groups for step in plan.steps)
        for step in plan.steps:
            if step.kind == "work_on_errors":
                continue
            for item in step.groups:
                seen[item.task_type] = day
                history.append(
                    replace(observation(item, age=-day), attempt_id=len(history) + 1)
                )
        if day > 14:
            assert all(day - seen[item.task_type] <= 14 for item in pool)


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
