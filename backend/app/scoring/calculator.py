"""Pure, deterministic scoring. Recompute from versioned result snapshots."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from json import dumps
from math import exp2, fsum
from types import MappingProxyType
from typing import Iterable, Mapping

from .config import DEFAULT_CONFIG, SKILLS, VERSION, ScoringConfig
from .evidence import Assistance, AttemptEvidence, Status, utc
from .priority import DiagnosticSignal, MasteryStatus, diagnostic_signal


@dataclass(frozen=True, slots=True)
class SkillScore:
    skill: str
    # All public numeric percentages except trend are on 0..100 scale.
    performance: float | None
    # The capped diagnostic cross-check is not the observed performance.
    balanced_performance: float | None
    confidence: float
    # Recency of the accepted evidence; independent of correctness and not
    # a probability of remembering or a second diagnostic threshold.
    freshness: float | None
    diagnostic_ready: bool
    mastery_status: MasteryStatus
    signal: DiagnosticSignal
    stability: float | None
    trend_pp: float | None
    recent_performance: float | None
    balanced_recent_performance: float | None
    effective_tasks: float
    evidence_count: int
    measured_points: int
    distinct_days: int
    distinct_groups: int
    span_days: int
    recent_distinct_days: int
    recent_distinct_groups: int
    recent_effective_tasks: float
    recent_diagnostic_ready: bool
    diagnostic_effective_tasks: float
    evidence_flags: tuple[str, ...]
    independent_count: int
    unknown_assistance_count: int
    repeated_errors: tuple[str, ...]
    error_counts: tuple[tuple[str, int], ...]
    exclusions: tuple[tuple[str, int], ...]
    mastery_blockers: tuple[str, ...]
    last_evidence_at: datetime | None

    @property
    def sufficient_evidence(self) -> bool:
        return not any(b in ("effective_tasks", "distinct_days", "distinct_groups", "spacing")
                       for b in self.mastery_blockers)


@dataclass(frozen=True, slots=True)
class KnowledgeProfile:
    user_id: int
    as_of: datetime
    model_version: str
    policy_id: str
    skills: tuple[SkillScore, ...]

    @property
    def by_skill(self) -> Mapping[str, SkillScore]:
        return MappingProxyType({s.skill: s for s in self.skills})

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id,
            "as_of": self.as_of.isoformat(),
            "model_version": self.model_version,
            "policy_id": self.policy_id,
            "skills": {
                s.skill: {
                    **asdict(s),
                    "mastery_status": s.mastery_status.value,
                    "signal": s.signal.value,
                    "last_evidence_at": s.last_evidence_at.isoformat() if s.last_evidence_at else None,
                    "sufficient_evidence": s.sufficient_evidence,
                    "error_counts": dict(s.error_counts),
                    "exclusions": dict(s.exclusions),
                } for s in self.skills
            },
        }


@dataclass(frozen=True, slots=True)
class _Sample:
    ev: AttemptEvidence
    day: date
    age_days: float
    weight: float
    performance_weight: float

    @property
    def x(self) -> float:
        assert self.ev.accuracy is not None
        return self.ev.accuracy


def _study_day(dt: datetime, cfg: ScoringConfig) -> date:
    return dt.astimezone(timezone(timedelta(hours=cfg.study_day_utc_offset_hours))).date()


def _latest_snapshots(user_id: int, events: Iterable[AttemptEvidence],
                      as_of: datetime) -> list[AttemptEvidence]:
    revisions: dict[int, dict[int, AttemptEvidence]] = defaultdict(dict)
    for ev in events:
        if not isinstance(ev, AttemptEvidence):
            raise TypeError("expected AttemptEvidence")
        if ev.user_id != user_id:
            raise ValueError("mixed-user evidence: reject entire calculation")
        if ev.received_at > as_of:
            continue
        old = revisions[ev.attempt_id].get(ev.revision)
        if old is not None and old != ev:
            raise ValueError("conflicting duplicate assessment revision")
        revisions[ev.attempt_id][ev.revision] = ev
    latest = []
    for versions in revisions.values():
        snapshots = [versions[k] for k in sorted(versions)]
        for a, b in zip(snapshots, snapshots[1:]):
            if a.identity != b.identity:
                raise ValueError("assessment revision altered attempt identity")
            if a.received_at > b.received_at:
                raise ValueError("assessment revision time is non-monotonic")
        latest.append(snapshots[-1])
    return sorted(latest, key=lambda ev: (ev.submitted_at, ev.attempt_id))


def _collect(events: list[AttemptEvidence]):
    selected: dict[str, list[AttemptEvidence]] = defaultdict(list)
    exclusions: dict[str, Counter] = defaultdict(Counter)
    identities: dict[str, tuple] = {}
    seen_content: set[str] = set()
    for ev in events:
        skill = ev.task_type
        # The adapter must supply stable keys across IDs/imports/versions;
        # group keys reflect shared stimulus, not only database task IDs.
        identity = (ev.task_type, ev.group_key)
        if ev.content_key in identities and identities[ev.content_key] != identity:
            raise ValueError("content key maps to conflicting task type/group")
        identities[ev.content_key] = identity
        if not ev.substantive or ev.status is Status.SKIPPED:
            exclusions[skill][ev.status.value if ev.status is not Status.GRADED else "empty"] += 1
            continue
        if ev.content_key in seen_content:
            exclusions[skill]["repeat"] += 1
            continue
        # First substantive submission reserves novelty even while AI grading
        # is pending or after known help: later repeated answers are not fresh.
        seen_content.add(ev.content_key)
        if ev.status is not Status.GRADED:
            exclusions[skill][ev.status.value] += 1
            continue
        if ev.assistance in (Assistance.ASSISTED, Assistance.SOLUTION_SEEN):
            exclusions[skill][ev.assistance.value] += 1
            continue
        selected[skill].append(ev)
    return selected, exclusions


def _samples(events: list[AttemptEvidence], as_of: datetime, cfg: ScoringConfig) -> list[_Sample]:
    # Apply dependence cap globally per shared stimulus within this skill.
    # Multiple positions inside one exam task already have coverage <= 1.
    group_coverage = defaultdict(float)
    for ev in events:
        group_coverage[ev.group_key] += ev.coverage
    adjusted = [(ev, _study_day(ev.submitted_at, cfg),
                 ev.coverage * min(1.0, cfg.dependent_group_cap / group_coverage[ev.group_key]))
                for ev in events]
    daily_coverage = defaultdict(float)
    for _, day, w in adjusted:
        daily_coverage[day] += w
    samples = []
    for ev, day, w in adjusted:
        age = max(0.0, (as_of - ev.submitted_at).total_seconds() / 86400)
        decay = exp2(-age / cfg.half_life_days)
        weight = w * min(1.0, cfg.daily_cap / daily_coverage[day]) * decay
        performance_weight = ev.coverage * decay
        if performance_weight > 0:
            samples.append(_Sample(ev, day, age, weight, performance_weight))
    return samples


def _avg(samples: list[_Sample], *, balanced: bool = True) -> float | None:
    # Observed performance has fixed per-observation weights at fixed as_of.
    # Dependency/day caps are only a separate diagnostic cross-check and
    # confidence evidence. They must never reweight the public performance.
    weights = [s.weight if balanced else s.performance_weight for s in samples]
    mass = fsum(weights)
    return fsum(s.x * w for s, w in zip(samples, weights)) / mass if mass > 0 else None


def _pct(v: float | None) -> float | None:
    return None if v is None else round(max(0.0, min(1.0, v)) * 100, 4)



def _below(value: float | None, target: float) -> bool:
    # Do not let machine roundoff at an exact threshold create opposite
    # diagnostic decisions for mathematically equal raw and balanced scores.
    # This tolerance is many orders smaller than the public display unit.
    return value is None or value < target - 1e-12


def _calculate_skill(skill: str, events: list[AttemptEvidence], excluded: Counter,
                     as_of: datetime, cfg: ScoringConfig) -> SkillScore:
    samples = _samples(events, as_of, cfg)
    performance = _avg(samples, balanced=False)
    balanced_performance = _avg(samples)
    mass = fsum(s.weight for s in samples)
    # Average the recency factor over the same dependency/day capped
    # evidence mass. A lone new result cannot reset a substantial old history
    # to 100%; repeats and ungraded attempts never enter this calculation.
    # At unchanged evidence, the factors halve after every 30 days by
    # default, while the common performance weight decay cancels out.
    freshness = (
        fsum((s.weight / mass) * exp2(-s.age_days / cfg.freshness_half_life_days)
             for s in samples) if mass > 0 else None
    )
    diversity = [s for s in samples if s.age_days <= cfg.diversity_window_days]
    groups = {s.ev.group_key for s in diversity}
    days = sorted({s.day for s in diversity})
    span = (days[-1] - days[0]).days if days else 0
    recent = [s for s in samples if s.age_days <= cfg.recent_days]
    recent_days = len({s.day for s in recent})
    recent_groups = len({s.ev.group_key for s in recent})
    recent_mass = fsum(s.weight for s in recent)
    diagnostic_mass = fsum(s.weight for s in diversity)
    recent_ready = (
        recent_days >= cfg.min_recent_days
        and recent_groups >= cfg.diagnostic_min_groups
        and recent_mass >= cfg.diagnostic_min_effective_tasks
    )
    recent_accuracy = _avg(recent, balanced=False)
    recent_balanced_accuracy = _avg(recent)
    diagnostic_ready = (diagnostic_mass >= cfg.diagnostic_min_effective_tasks and
                        len(groups) >= cfg.diagnostic_min_groups)
    confidence = min(1.0, mass / cfg.effective_tasks_target,
                     (len(days) + 1) / (cfg.min_days + 1),
                     (len(groups) + 1) / (cfg.min_groups + 1),
                     (span + 2) / (cfg.min_span_days + 2)) if samples else 0.0

    by_day = defaultdict(list)
    for s in diversity:
        by_day[s.day].append(s)
    daily = [(day, _avg(by_day[day]), fsum(s.weight for s in by_day[day])) for day in days]
    stability = None
    if len(daily) >= cfg.min_stability_days and diagnostic_ready:
        # Weighted variability of daily accuracy, not accuracy itself.
        total = fsum(w for _, _, w in daily)
        mu = fsum(x * w for _, x, w in daily) / total
        variance = fsum(w * (x - mu) ** 2 for _, x, w in daily) / total
        # On [0,1] variance is at most 1/4. The squared dispersion penalty
        # removes the square-root cliff on a small number of isolated slips.
        # This is a conservative MVP heuristic, not a calibrated probability.
        stability = max(0.0, 1.0 - 4.0 * variance)
    trend = None
    if len(daily) >= cfg.min_trend_days:
        midpoint = len(daily) // 2
        old_days = {d for d, _, _ in daily[:midpoint]}
        new_days = {d for d, _, _ in daily[midpoint:]}
        old = [s for s in diversity if s.day in old_days]
        new = [s for s in diversity if s.day in new_days]
        # Both halves must have diagnostic mass and independent groups.
        if all(fsum(s.weight for s in half) >= cfg.diagnostic_min_effective_tasks
               and len({s.ev.group_key for s in half}) >= cfg.diagnostic_min_groups
               for half in (old, new)):
            trend = (_avg(new) - _avg(old)) * 100

    tags = Counter(tag for s in samples for tag in s.ev.error_tags)
    error_groups = defaultdict(set)
    for s in recent:
        for tag in s.ev.error_tags:
            error_groups[tag].add(s.ev.group_key)
    repeated_errors = tuple(sorted(tag for tag, keys in error_groups.items()
                                   if len(keys) >= cfg.recurring_error_groups))

    blockers = []
    if mass < cfg.effective_tasks_target:
        blockers.append("effective_tasks")
    if len(days) < cfg.min_days:
        blockers.append("distinct_days")
    if len(groups) < cfg.min_groups:
        blockers.append("distinct_groups")
    if span < cfg.min_span_days:
        blockers.append("spacing")
    sufficient = not blockers
    if not sufficient:
        confidence = min(confidence, 0.999999)
    if _below(performance, cfg.mastery_accuracy):
        blockers.append("accuracy")
    if _below(balanced_performance, cfg.mastery_accuracy):
        blockers.append("balanced_accuracy")
    if recent_days < cfg.min_recent_days:
        blockers.append("recent_days")
    if recent_groups < cfg.diagnostic_min_groups:
        blockers.append("recent_distinct_groups")
    if recent_mass < cfg.diagnostic_min_effective_tasks:
        blockers.append("recent_effective_tasks")
    if _below(recent_accuracy, cfg.mastery_recent_accuracy):
        blockers.append("recent_accuracy")
    if _below(recent_balanced_accuracy, cfg.mastery_recent_accuracy):
        blockers.append("balanced_recent_accuracy")
    if _below(stability, cfg.mastery_stability):
        blockers.append("stability")
    if repeated_errors:
        blockers.append("recurring_errors")

    if performance is None:
        status = MasteryStatus.UNASSESSED
    elif not sufficient:
        status = MasteryStatus.INSUFFICIENT_EVIDENCE
    elif blockers:
        status = MasteryStatus.DEVELOPING
    else:
        status = MasteryStatus.CONFIRMED

    last_evidence_at = max((s.ev.submitted_at for s in samples), default=None)
    stale = last_evidence_at is not None and (
        (as_of - last_evidence_at).total_seconds() > cfg.recent_days * 86400
    )
    recent_improved = (
        performance is not None and balanced_performance is not None
        and recent_accuracy is not None and recent_balanced_accuracy is not None
        and not _below(recent_accuracy - performance, cfg.diagnostic_progress_delta)
        and not _below(recent_balanced_accuracy - balanced_performance, cfg.diagnostic_progress_delta)
    )
    flags = []
    if not samples:
        flags.append("no_usable_evidence")
    if not recent_ready:
        flags.append("recent_evidence_insufficient")
    if not diagnostic_ready:
        flags.append("diagnostic_evidence_insufficient")
    if any(s.ev.assistance is Assistance.UNKNOWN for s in samples):
        flags.append("unknown_assistance")
    # These are historical exclusion indicators, not a claim that the
    # assessment service is currently unavailable. Capabilities are separate.
    for key in ("pending", "unreliable", "technical_failure", "repeat", "assisted", "solution_seen", "skipped"):
        if excluded[key]:
            flags.append(f"excluded_{key}")

    return SkillScore(
        skill=skill,
        performance=_pct(performance),
        balanced_performance=_pct(balanced_performance),
        confidence=_pct(confidence),
        freshness=_pct(freshness),
        mastery_status=status,
        diagnostic_ready=diagnostic_ready,
        signal=diagnostic_signal(
            status, blockers, ready=diagnostic_ready, recent_ready=recent_ready,
            sufficient=sufficient, stale=stale, recent_improved=recent_improved,
        ),
        stability=_pct(stability),
        trend_pp=round(trend, 4) if trend is not None else None,
        recent_performance=_pct(recent_accuracy),
        balanced_recent_performance=_pct(recent_balanced_accuracy),
        effective_tasks=round(mass, 6),
        evidence_count=len(samples),
        measured_points=sum(s.ev.measured_max for s in samples),
        distinct_days=len(days),
        distinct_groups=len(groups),
        span_days=span,
        recent_distinct_days=recent_days,
        recent_distinct_groups=recent_groups,
        recent_effective_tasks=round(recent_mass, 6),
        recent_diagnostic_ready=recent_ready,
        diagnostic_effective_tasks=round(diagnostic_mass, 6),
        evidence_flags=tuple(flags),
        independent_count=sum(s.ev.assistance is Assistance.INDEPENDENT for s in samples),
        unknown_assistance_count=sum(s.ev.assistance is Assistance.UNKNOWN for s in samples),
        repeated_errors=repeated_errors,
        error_counts=tuple(sorted(tags.items())),
        exclusions=tuple(sorted(excluded.items())),
        mastery_blockers=tuple(blockers),
        last_evidence_at=last_evidence_at,
    )


def calculate_profile(user_id: int, events: Iterable[AttemptEvidence], *,
                      as_of: datetime, config: ScoringConfig = DEFAULT_CONFIG) -> KnowledgeProfile:
    """Pure calculation. All evidence must belong to one user. No database/API side effects."""
    if type(user_id) is not int or user_id < 1:
        raise ValueError("user_id must be a positive integer")
    if not isinstance(config, ScoringConfig):
        raise TypeError("config must be ScoringConfig")
    as_of = utc(as_of)
    latest = _latest_snapshots(user_id, events, as_of)
    evidence, exclusions = _collect(latest)
    policy = sha256(dumps({"model_version": VERSION, "config": asdict(config)}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return KnowledgeProfile(
        user_id, as_of, VERSION, policy,
        tuple(_calculate_skill(s, evidence[s], exclusions[s], as_of, config) for s in SKILLS)
    )
