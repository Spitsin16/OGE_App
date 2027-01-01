"""Planning preferences and utility. Values rank alternatives, not predicted grades."""

from bisect import bisect_right
from collections.abc import Iterable, Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from backend.app.scoring.calculator import SkillScore
from backend.app.scoring.config import DEFAULT_CONFIG, TASK_SPECS
from backend.app.scoring.evidence import utc
from backend.app.scoring.priority import DiagnosticSignal

COVERAGE_INTERVAL = timedelta(days=7)
STUDY_OFFSET = timedelta(hours=DEFAULT_CONFIG.study_day_utc_offset_hours)
# Experimental practice targets, independent of exam grade boundaries.
TARGET = {3: 0.55, 4: 0.75, 5: 0.90, None: 0.75}
ACTION = {
    DiagnosticSignal.RECOVER_SKILL: 0.32,
    DiagnosticSignal.IMPROVE_SKILL: 0.25,
    DiagnosticSignal.VALIDATE_SKILL: 0.15,
    DiagnosticSignal.VERIFY_PROGRESS: 0.13,
    DiagnosticSignal.REFRESH_EVIDENCE: 0.09,
    DiagnosticSignal.COLLECT_EVIDENCE: 0.05,
    DiagnosticSignal.CONSOLIDATE_SKILL: 0.04,
    DiagnosticSignal.MAINTAIN: 0.0,
}


@dataclass(frozen=True, slots=True)
class PreparationGoal:
    target_grade: int | None = None
    days_to_exam: int | None = None

    @property
    def urgency(self) -> float:
        days = self.days_to_exam
        return 0.0 if days is None or days < 0 else 30 / (30 + days)

    @property
    def final_week(self) -> float:
        days = self.days_to_exam
        return 1 - days / 7 if days is not None and 0 <= days <= 7 else 0.0


DEFAULT_GOAL = PreparationGoal()


def study_date(now: datetime) -> date:
    return (utc(now) + STUDY_OFFSET).date()


@dataclass(frozen=True, slots=True)
class TaskGroup:
    task_id: int
    task_type: str
    exam_task_ids: tuple[int, ...]
    content_key: str
    minutes: int
    minimum_minutes: int = 1


@dataclass(frozen=True, slots=True)
class Candidate:
    group: TaskGroup
    value: int
    familiar: bool
    coverage_bonus: int = 0


def _coverage_bonus(
    active_days: list[date], last: datetime | None, goal: PreparationGoal
) -> int:
    """Reward the first set of a neglected format once per plan.

    Count distinct days with actual practice. A holiday, a full test on one
    day and a late provider response must not create artificial urgency.
    """
    skipped = len(active_days)
    if last:
        skipped -= bisect_right(active_days, study_date(last))
    delay = min(14, max(0, skipped - 2))
    return round(
        10_000 * (1.25 * delay + 0.12 * delay**2) * (1 - 0.5 * goal.final_week)
    )


def skill_need(score: SkillScore, goal: PreparationGoal, coverage: float) -> float:
    """Combine the need to diagnose, improve and retain a skill per exam point."""
    urgency = goal.urgency
    target = TARGET[goal.target_grade]
    confidence = score.confidence / 100
    freshness = (score.freshness or 0) / 100
    # A single miss warrants another observation, not a confirmed gap.
    evidence = (0.5 * score.diagnostic_ready + 0.5 * confidence) * freshness
    diagnosis = (1 - evidence) * (0.26 - 0.16 * urgency)
    practice = 0.0
    protect = 0.0
    if score.performance is not None:
        performance = score.performance / 100
        gap = max(0.0, target - performance)
        instability = 0.0 if score.stability is None else 1 - score.stability / 100
        # A steep rise after the audit also deserves a cross-check, but only
        # when the scoring engine explicitly asks us to verify progress.
        trend = score.trend_pp or 0
        change = (
            abs(trend)
            if score.signal is DiagnosticSignal.VERIFY_PROGRESS
            else max(0, -trend)
        )
        risk = (
            0.14 * instability
            + 0.12 * min(1.0, change / 30)
            + 0.10 * bool(score.repeated_errors)
        )
        # A large, confirmed gap can justify spending a whole session on
        # one set instead of several short exercises in stronger skills.
        focus = 3 * gap**2 if score.diagnostic_ready else 0
        practice = evidence * (gap * (1 + urgency) + risk + focus)
        # In the last few days favour attainable tasks over new material.
        near_goal = max(0.0, 1 - abs(target - performance) / 0.35)
        protect = goal.final_week * evidence * (0.35 * performance + 0.65 * near_goal)

    return (
        0.12
        + diagnosis
        + 0.16 * coverage
        + (ACTION[score.signal] + practice) * (1 - 0.65 * goal.final_week)
        + protect
    )


def rank_groups(
    groups: list[TaskGroup],
    *,
    minutes: int,
    as_of: datetime,
    profile: Mapping[str, SkillScore],
    last_practiced: Mapping[str, datetime],
    seen_content: Mapping[str, datetime],
    goal: PreparationGoal,
    active_days: Iterable[date] = (),
    coverage_after: timedelta = COVERAGE_INTERVAL,
    pending_followups: AbstractSet[str] = frozenset(),
) -> list[Candidate]:
    """Apply soft priorities only after access and content exclusions."""
    oldest = datetime.min.replace(tzinfo=UTC)
    dates = sorted(set(active_days))
    needs = {}
    bonuses = {}
    for kind, score in profile.items():
        last = last_practiced.get(kind)
        age = (as_of - last) / coverage_after if last else 1
        coverage = max(0.0, min(1.0, age))
        needs[kind] = skill_need(score, goal, coverage)
        bonuses[kind] = _coverage_bonus(dates, last, goal)

    ranked = []
    for group in groups:
        if not group.minimum_minutes <= group.minutes <= minutes:
            continue
        kind = group.task_type
        familiar = group.content_key in seen_content
        points = len(group.exam_task_ids) * TASK_SPECS[kind].max_score
        value = needs[kind] * points
        if familiar:
            value *= 0.35
        elif kind in pending_followups:
            value += 0.4 * points
        # A long session near the exam should leave room for lighter practice.
        value *= 1 - 0.45 * goal.final_week * min(1, group.minutes / 30)
        ranked.append(Candidate(group, round(value * 10_000), familiar, bonuses[kind]))

    ranked.sort(
        key=lambda c: (
            -(c.value + c.coverage_bonus),
            c.familiar,
            seen_content.get(c.group.content_key, oldest),
            c.group.task_id,
        )
    )
    # A copied group is a single choice. Prefer the higher ranked copy.
    unique = {}
    for candidate in ranked:
        unique.setdefault(candidate.group.content_key, candidate)
    return list(unique.values())
