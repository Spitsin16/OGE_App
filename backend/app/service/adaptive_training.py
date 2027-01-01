"""One-off practice selected for the time the student has right now."""

from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.planning import (
    DEFAULT_GOAL,
    PreparationGoal,
    TaskGroup,
    choose_groups,
    rank_groups,
    study_date,
)
from backend.app.scoring.calculator import KnowledgeProfile
from backend.app.scoring.evidence import AttemptEvidence, Status
from backend.app.scoring.profile_repository import load_profile_with_evidence
from backend.app.service.ai_practice import load_ai_groups
from backend.app.service.ai_quota import get_quotas
from backend.app.service.daily_schedule import REVIEW_INTERVAL
from backend.app.service.planning_context import personalize_practice
from backend.app.service.practice import load_closed_groups
from backend.app.service.practice_reservations import daily_content


def select_practice(
    groups: list[TaskGroup],
    profile: KnowledgeProfile,
    evidence: tuple[AttemptEvidence, ...],
    reserved: set[str],
    *,
    minutes: int,
    as_of: datetime,
    goal: PreparationGoal = DEFAULT_GOAL,
) -> tuple[TaskGroup, ...]:
    last_practiced = {}
    active_days = set()
    seen = {}
    excluded = set(reserved)
    for result in evidence:
        if result.received_at > as_of:
            continue
        # The oral adapter namespaces its scoring keys. The bank shares a
        # single content identity across oral, written and copied materials.
        key = result.group_key.removeprefix("oral:")
        if result.status is Status.PENDING:
            excluded.add(key)
            continue
        if result.status not in (Status.GRADED, Status.UNRELIABLE):
            continue
        # A transcript means that a text was read, not that it was read well.
        at = result.submitted_at
        active_days.add(study_date(at))
        skill = result.task_type
        last_practiced[skill] = max(at, last_practiced.get(skill, at))
        seen[key] = max(at, seen.get(key, at))
        if as_of - at < REVIEW_INTERVAL:
            excluded.add(key)

    candidates = rank_groups(
        [group for group in groups if group.content_key not in excluded],
        goal=goal,
        minutes=minutes,
        as_of=as_of,
        profile=profile.by_skill,
        last_practiced=last_practiced,
        active_days=active_days,
        seen_content=seen,
    )
    return choose_groups(candidates, minutes)


async def select_training_groups(
    db: AsyncSession,
    user_id: int,
    subscription_id: int,
    *,
    minutes: int,
    as_of: datetime,
) -> tuple[TaskGroup, ...]:
    """Run under the account lock. No provider calls or paid reservations."""
    profile, evidence = await load_profile_with_evidence(db, user_id, as_of=as_of)
    reserved = await daily_content(db, user_id, study_date(as_of))
    quotas = await get_quotas(
        db, audit_id=None, subscription_id=subscription_id, now=as_of
    )
    groups = await load_closed_groups(db, require_complete=True)
    groups.extend(await load_ai_groups(db, quotas))
    goal, groups = await personalize_practice(db, user_id, groups, as_of=as_of)
    return select_practice(
        groups, profile, evidence, reserved, minutes=minutes, as_of=as_of, goal=goal
    )
