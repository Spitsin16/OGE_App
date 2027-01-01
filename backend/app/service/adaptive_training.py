"""One-off practice selected for the time the student has right now."""

from collections import Counter
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from backend.app.scoring.calculator import KnowledgeProfile
from backend.app.scoring.config import TASK_SPECS
from backend.app.scoring.evidence import AttemptEvidence, Status
from backend.app.scoring.profile_repository import load_profile_with_evidence
from backend.app.service.ai_practice import load_ai_groups
from backend.app.service.ai_quota import get_quotas
from backend.app.service.daily_schedule import REVIEW_INTERVAL, study_date
from backend.app.service.practice import TaskGroup, load_closed_groups, ordered_practice
from backend.app.service.practice_reservations import daily_content


def _fill_time(groups: list[TaskGroup], minutes: int) -> tuple[TaskGroup, ...]:
    """Keep the priority anchor. Fit whole groups into the remaining time.

    For each attainable duration remember the earliest ranked combination.
    Descending updates prevent picking the same group twice.
    """
    if not groups:
        return ()
    anchor = groups[0]
    remaining = minutes - anchor.minutes
    best: dict[int, tuple[int, ...]] = {0: ()}
    for index, group in enumerate(groups[1:], 1):
        for total in range(remaining, group.minutes - 1, -1):
            prefix = best.get(total - group.minutes)
            if prefix is None:
                continue
            candidate = (*prefix, index)
            if total not in best or candidate < best[total]:
                best[total] = candidate
    return (anchor, *(groups[i] for i in best[max(best)]))


def select_practice(
    groups: list[TaskGroup],
    profile: KnowledgeProfile,
    evidence: tuple[AttemptEvidence, ...],
    reserved: set[str],
    *,
    minutes: int,
    as_of: datetime,
) -> tuple[TaskGroup, ...]:
    last_practiced = {}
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
        at = result.received_at
        skill = result.task_type
        last_practiced[skill] = max(at, last_practiced.get(skill, at))
        seen[key] = max(at, seen.get(key, at))
        if as_of - at < REVIEW_INTERVAL:
            excluded.add(key)

    ordered = ordered_practice(
        groups,
        minutes=minutes,
        as_of=as_of,
        profile=profile.by_skill,
        last_practiced=last_practiced,
        seen_content=seen,
    )
    choices = []
    counts = Counter()
    for group in ordered:
        if group.content_key in excluded:
            continue
        kind = group.task_type
        if TASK_SPECS[kind].ai and counts[kind]:
            continue
        # Prefer new material, then one set per skill before a second set.
        # Python's stable sort preserves the planner's order within each round.
        choices.append((group.content_key in seen, counts[kind], group))
        excluded.add(group.content_key)
        counts[kind] += 1
    choices.sort(key=lambda row: row[:2])
    return _fill_time([group for _, _, group in choices], minutes)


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
    return select_practice(
        groups, profile, evidence, reserved, minutes=minutes, as_of=as_of
    )
