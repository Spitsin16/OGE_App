"""Pure, deterministic scoring. Recompute from versioned result snapshots."""
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from json import dumps
from math import exp2, fsum
from types import MappingProxyType
from typing import Iterable, Mapping

from .config import DEFAULT_CONFIG, SKILLS, VERSION, ScoringConfig
from .evidence import Assistance, AttemptEvidence, Status, utc
from .priority import DiagnosticSignal, MasteryStatus
from .error_history import unresolved_errors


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
    # The diagnostic conclusion is anchored to the last usable grade.
    # These fields explain that decision; the metrics above are current.
    decision_reason: str = "no_observations"
    assessment_at: datetime | None = None
    assessment_mastery_status: MasteryStatus | None = None
    assessment_signal: DiagnosticSignal | None = None
    baseline_kind: str | None = None
    baseline_at: datetime | None = None
    baseline_performance: float | None = None
    baseline_balanced_performance: float | None = None
    baseline_effective_tasks: float = 0.0
    baseline_ready: bool = False
    baseline_strong: bool = False
    comparison_performance: float | None = None
    comparison_balanced_performance: float | None = None
    comparison_effective_tasks: float = 0.0
    comparison_novel_effective_tasks: float = 0.0
    comparison_novel_groups: int = 0
    comparison_ready: bool = False
    comparison_delta_pp: float | None = None
    comparison_balanced_delta_pp: float | None = None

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
    audit_completed_at: datetime | None = None

    @property
    def by_skill(self) -> Mapping[str, SkillScore]:
        return MappingProxyType({s.skill: s for s in self.skills})

    def to_dict(self) -> dict:
        return {
            "user_id": self.user_id,
            "as_of": self.as_of.isoformat(),
            "model_version": self.model_version,
            "policy_id": self.policy_id,
            "audit_completed_at": self.audit_completed_at.isoformat() if self.audit_completed_at else None,
            "skills": {
                s.skill: {
                    **asdict(s),
                    "mastery_status": s.mastery_status.value,
                    "signal": s.signal.value,
                    "last_evidence_at": s.last_evidence_at.isoformat() if s.last_evidence_at else None,
                    "assessment_at": s.assessment_at.isoformat() if s.assessment_at else None,
                    "assessment_signal": s.assessment_signal.value if s.assessment_signal else None,
                    "assessment_mastery_status": s.assessment_mastery_status.value if s.assessment_mastery_status else None,
                    "baseline_at": s.baseline_at.isoformat() if s.baseline_at else None,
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


def _measure_skill(skill: str, samples: list[_Sample], excluded: Counter,
                   cfg: ScoringConfig, repeated_errors: tuple[str, ...]) -> SkillScore:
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
        signal=DiagnosticSignal.COLLECT_EVIDENCE,  # filled by the diagnostic policy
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


@dataclass(frozen=True, slots=True)
class _Window:
    raw: float | None
    balanced: float | None
    mass: float
    groups: frozenset[str]
    days: int
    span: int

    def ready(self, cfg: ScoringConfig) -> bool:
        return self.mass >= cfg.diagnostic_min_effective_tasks and len(self.groups) >= cfg.diagnostic_min_groups

    def fresh_ready(self, cfg: ScoringConfig) -> bool:
        return self.ready(cfg) and self.days >= cfg.min_recent_days

    def high(self, target: float) -> bool:
        return not _below(self.raw, target) and not _below(self.balanced, target)

    def low(self, target: float) -> bool:
        return self.raw is not None and self.balanced is not None and _below(self.raw, target) and _below(self.balanced, target)

    def strong(self, cfg: ScoringConfig) -> bool:
        return (self.mass >= cfg.effective_tasks_target and len(self.groups) >= cfg.min_groups
                and self.days >= cfg.min_days and self.span >= cfg.min_span_days and self.high(cfg.mastery_accuracy))

    def disagreement(self, target: float, cfg: ScoringConfig) -> bool:
        return (self.raw is not None and self.balanced is not None
                and _below(self.raw, target) != _below(self.balanced, target)
                and not _below(abs(self.raw - self.balanced), cfg.diagnostic_disagreement_delta))


def _window(samples: list[_Sample]) -> _Window:
    days = {s.day for s in samples}
    return _Window(_avg(samples, balanced=False), _avg(samples), fsum(s.weight for s in samples),
                   frozenset(s.ev.group_key for s in samples), len(days),
                   (max(days) - min(days)).days if days else 0)


@dataclass(frozen=True, slots=True)
class _Decision:
    signal: DiagnosticSignal
    reason: str
    baseline_kind: str
    baseline_at: datetime
    baseline: _Window
    comparison: _Window
    novel: _Window
    comparison_ids: frozenset[int]

    @property
    def deltas(self) -> tuple[float | None, float | None]:
        if self.baseline.raw is None or self.comparison.raw is None:
            return None, None
        return (self.comparison.raw - self.baseline.raw,
                self.comparison.balanced - self.baseline.balanced)

    def comparison_ready(self, cfg: ScoringConfig) -> bool:
        return self.comparison.fresh_ready(cfg) and self.novel.fresh_ready(cfg)


def _diagnose(score: SkillScore, events: list[AttemptEvidence], samples: list[_Sample],
              at: datetime, cfg: ScoringConfig, audit_completed_at: datetime | None) -> _Decision:
    """Compare disjoint evidence windows at the time of an actual assessment."""
    recent = [s for s in samples if s.age_days <= cfg.recent_days]
    earlier = [s.ev for s in samples if cfg.recent_days < s.age_days <= cfg.diversity_window_days]
    current = _window(recent)
    overall = _window(samples)
    reference = at - timedelta(days=cfg.recent_days)
    previous = _window(_samples(earlier, reference, cfg))
    kind = "prior_window"
    comparison = recent

    if audit_completed_at is not None and audit_completed_at <= at:
        # Prefer prior post-audit practice; otherwise use the completed
        # audit, even when both phases are inside the fresh window.
        practice = [e for e in earlier if not e.belongs_to_audit and e.submitted_at > audit_completed_at]
        prospective = [s for s in recent if not s.ev.belongs_to_audit and s.ev.submitted_at > audit_completed_at]
        prior_practice = _window(_samples(practice, reference, cfg))
        if prior_practice.ready(cfg):
            previous, kind, comparison = prior_practice, "prior_practice", prospective
        elif (at - audit_completed_at) <= timedelta(days=cfg.diversity_window_days):
            # A linked oral result may be finalized milliseconds after
            # Audit.completed_at within the same transaction. Actual item
            # membership is stronger evidence than that timestamp ordering.
            # Only grades already visible at the assessment anchor are used.
            audit = [e for e in events if e.belongs_to_audit
                     and (e.audit_observation is True or e.received_at <= audit_completed_at)
                     and audit_completed_at - timedelta(days=cfg.diversity_window_days)
                     <= e.submitted_at <= audit_completed_at]
            previous = _window(_samples(audit, audit_completed_at, cfg))
            reference, kind, comparison = audit_completed_at, "completed_audit", prospective
        else:
            # Do not silently include expired audit results in prior practice.
            previous, kind, comparison = prior_practice, "prior_practice", prospective

    comp = _window(comparison)
    novel = _window([s for s in comparison if s.ev.group_key not in previous.groups])
    compare_ready = comp.fresh_ready(cfg) and novel.fresh_ready(cfg)
    previous_known = previous.ready(cfg)
    if not previous_known:
        # A previously meaningful (but now very old) sample needs refresh,
        # not collection from scratch.
        older = [e for e in events if at - e.submitted_at > timedelta(days=cfg.recent_days)]
        if older:
            old_at = max(e.submitted_at for e in older)
            eligible = [e for e in older if old_at - e.submitted_at <= timedelta(days=cfg.diversity_window_days)]
            previous_known = _window(_samples(eligible, old_at, cfg)).ready(cfg)
    ids = frozenset(s.ev.attempt_id for s in comparison)

    def result(signal, reason):
        return _Decision(signal, reason, kind, reference, previous, comp, novel, ids)

    S = DiagnosticSignal
    if score.mastery_status is MasteryStatus.CONFIRMED:
        return result(S.MAINTAIN, "mastery_confirmed")
    if not samples:
        return result(S.COLLECT_EVIDENCE, "no_usable_evidence" if score.exclusions else "no_observations")
    if not recent:
        return (result(S.REFRESH_EVIDENCE, "old_meaningful_evidence") if previous_known
                else result(S.COLLECT_EVIDENCE, "old_insufficient_evidence"))
    if comp.ready(cfg) and comp.disagreement(cfg.mastery_recent_accuracy, cfg):
        return result(S.VALIDATE_SKILL, "material_comparison_disagreement")
    if previous.ready(cfg) and comp.raw is not None:
        deltas = (comp.raw - previous.raw, comp.balanced - previous.balanced)
        if previous.strong(cfg) and comp.low(cfg.mastery_recent_accuracy) and not _below(-max(deltas), cfg.diagnostic_progress_delta):
            return (result(S.RECOVER_SKILL, "measured_decline") if compare_ready
                    else result(S.VALIDATE_SKILL, "possible_decline_insufficient_new_evidence"))
        if previous.low(cfg.mastery_accuracy) and comp.high(cfg.mastery_recent_accuracy) and not _below(min(deltas), cfg.diagnostic_progress_delta):
            return (result(S.VERIFY_PROGRESS, "measured_progress") if compare_ready
                    else result(S.VALIDATE_SKILL, "possible_progress_insufficient_new_evidence"))
    # Once post-audit practice is independently diagnostic, do not diagnose
    # weakness from a mixture dominated by the audit. An insufficient audit
    # may not prove improvement, but it should not mask strong practice.
    diagnostic_current = comp if kind != "prior_window" and comp.ready(cfg) else current
    if diagnostic_current.ready(cfg) and diagnostic_current.disagreement(cfg.mastery_recent_accuracy, cfg):
        return result(S.VALIDATE_SKILL, "material_current_disagreement")
    if diagnostic_current.ready(cfg) and diagnostic_current.low(cfg.mastery_recent_accuracy):
        return result(S.IMPROVE_SKILL, "current_weakness")
    if not diagnostic_current.fresh_ready(cfg) and score.diagnostic_ready and overall.disagreement(cfg.mastery_accuracy, cfg):
        return result(S.VALIDATE_SKILL, "material_historical_disagreement")
    if not diagnostic_current.fresh_ready(cfg) and previous_known:
        return result(S.REFRESH_EVIDENCE, "fresh_evidence_insufficient")
    if not score.sufficient_evidence:
        return result(S.COLLECT_EVIDENCE, "history_insufficient")
    if not diagnostic_current.fresh_ready(cfg):
        return result(S.REFRESH_EVIDENCE, "fresh_evidence_insufficient")
    return result(S.CONSOLIDATE_SKILL,
                  "unresolved_recurring_errors" if score.repeated_errors else "current_adequate_not_confirmed")


def _mastery_interrupted(samples: list[_Sample], anchor_at: datetime, as_of: datetime,
                         cfg: ScoringConfig) -> bool:
    """Check all intermediate window expirations without replaying the profile.

    Called only if both endpoint statuses pass. Mass and diversity are
    monotone while idle; accuracy and stability need not be. Fixed weights
    at a common date differ from past weights only by a shared factor.
    Reconstruct the intermediate suffixes backwards, adding tied timestamps
    together. A lost confirmation cannot spontaneously return.
    """
    def windows(days):
        live = []
        expired = defaultdict(list)
        for sample in samples:
            cutoff = sample.ev.submitted_at + timedelta(days=days)
            if cutoff >= as_of:
                live.append(sample)
            elif cutoff >= anchor_at:
                expired[cutoff].append(sample)
        return live, [expired[t] for t in sorted(expired, reverse=True)]

    recent, expired = windows(cfg.recent_days)
    if expired:
        raw = fsum(s.performance_weight for s in recent)
        raw_points = fsum(s.performance_weight * s.x for s in recent)
        balanced = fsum(s.weight for s in recent)
        balanced_points = fsum(s.weight * s.x for s in recent)
        for batch in expired:
            # The endpoint and final anchor already passed. Each addition
            # restores the preceding fresh-window composition.
            raw = fsum((raw, *(s.performance_weight for s in batch)))
            raw_points = fsum((raw_points, *(s.performance_weight * s.x for s in batch)))
            balanced = fsum((balanced, *(s.weight for s in batch)))
            balanced_points = fsum((balanced_points, *(s.weight * s.x for s in batch)))
            if _below(raw_points / raw, cfg.mastery_recent_accuracy) or _below(balanced_points / balanced, cfg.mastery_recent_accuracy):
                return True

    diversity, expired = windows(cfg.diversity_window_days)
    if expired:
        daily = defaultdict(lambda: (0.0, 0.0))

        def add(batch):
            for sample in batch:
                w, wx = daily[sample.day]
                daily[sample.day] = (fsum((w, sample.weight)),
                                     fsum((wx, sample.weight * sample.x)))

        add(diversity)
        for batch in expired:
            add(batch)
            total = fsum(w for w, _ in daily.values())
            mu = fsum(wx for _, wx in daily.values()) / total
            variance = fsum(w * (wx / w - mu) ** 2 for w, wx in daily.values()) / total
            if _below(max(0.0, 1.0 - 4.0 * variance), cfg.mastery_stability):
                return True
    return False


def _idle_action(decision: _Decision, anchor: SkillScore, current: SkillScore,
                 samples: list[_Sample], anchor_at: datetime, as_of: datetime,
                 cfg: ScoringConfig) -> tuple[DiagnosticSignal, str]:
    """The passage of time can expire evidence, not invent new conclusions."""
    S = DiagnosticSignal
    active = [s for s in samples if s.age_days <= cfg.recent_days]
    active_window = _window(active)
    signal = decision.signal
    if signal is S.MAINTAIN:
        if current.mastery_status is MasteryStatus.CONFIRMED:
            if not _mastery_interrupted(samples, anchor_at, as_of, cfg):
                return signal, decision.reason
            return S.REFRESH_EVIDENCE, "mastery_reconfirmation_required"
        return S.REFRESH_EVIDENCE, "prior_mastery_evidence_expired"
    if signal in (S.VERIFY_PROGRESS, S.RECOVER_SKILL):
        still = [s for s in active if s.ev.attempt_id in decision.comparison_ids]
        novel = [s for s in still if s.ev.group_key not in decision.baseline.groups]
        if _window(still).fresh_ready(cfg) and _window(novel).fresh_ready(cfg):
            return signal, decision.reason
        return S.REFRESH_EVIDENCE, "change_evidence_expired"
    if signal is S.IMPROVE_SKILL:
        return (signal, decision.reason) if active_window.ready(cfg) else (S.REFRESH_EVIDENCE, "weak_evidence_expired")
    if signal is S.CONSOLIDATE_SKILL:
        return ((signal, decision.reason) if active_window.fresh_ready(cfg) and current.sufficient_evidence
                else (S.REFRESH_EVIDENCE, "consolidation_evidence_expired"))
    if signal is S.VALIDATE_SKILL:
        return (signal, decision.reason) if active else (S.REFRESH_EVIDENCE, "verification_evidence_expired")
    if signal is S.REFRESH_EVIDENCE:
        return signal, decision.reason
    if not active and anchor.diagnostic_ready:
        return S.REFRESH_EVIDENCE, "preliminary_evidence_expired"
    return S.COLLECT_EVIDENCE, decision.reason


def _calculate_skill(skill: str, events: list[AttemptEvidence], excluded: Counter,
                     as_of: datetime, cfg: ScoringConfig,
                     audit_completed_at: datetime | None) -> SkillScore:
    samples = _samples(events, as_of, cfg)
    errors = unresolved_errors(events, cfg)
    current = _measure_skill(skill, samples, excluded, cfg, errors)
    if not samples:
        return replace(current, decision_reason="no_usable_evidence" if excluded else "no_observations")
    # Use the currently accepted set, not obsolete/revoked snapshots. A late
    # or revised usable grade moves the assessment anchor to its receipt time.
    at = max(e.received_at for e in events)
    if at == as_of:
        anchor, anchor_samples = current, samples
    else:
        anchor_samples = _samples(events, at, cfg)
        anchor = _measure_skill(skill, anchor_samples, excluded, cfg, errors)
    decision = _diagnose(anchor, events, anchor_samples, at, cfg, audit_completed_at)
    signal, reason = ((decision.signal, decision.reason) if at == as_of
                      else _idle_action(decision, anchor, current, samples, at, as_of, cfg))
    # A threshold may pass merely because old low-scoring days disappear.
    # Do not promote the status without new usable observations.
    if current.mastery_status is MasteryStatus.CONFIRMED and signal is not DiagnosticSignal.MAINTAIN:
        current = replace(current, mastery_status=MasteryStatus.DEVELOPING,
                          mastery_blockers=(*current.mastery_blockers, "assessment_required"))
    raw_delta, balanced_delta = decision.deltas
    previous, comp, novel = decision.baseline, decision.comparison, decision.novel
    return replace(
        current, signal=signal, decision_reason=reason,
        assessment_at=at, assessment_signal=decision.signal,
        assessment_mastery_status=anchor.mastery_status,
        baseline_kind=decision.baseline_kind, baseline_at=decision.baseline_at,
        baseline_performance=_pct(previous.raw), baseline_balanced_performance=_pct(previous.balanced),
        baseline_effective_tasks=round(previous.mass, 6), baseline_ready=previous.ready(cfg),
        baseline_strong=previous.strong(cfg),
        comparison_performance=_pct(comp.raw), comparison_balanced_performance=_pct(comp.balanced),
        comparison_effective_tasks=round(comp.mass, 6),
        comparison_novel_effective_tasks=round(novel.mass, 6),
        comparison_novel_groups=len(novel.groups), comparison_ready=decision.comparison_ready(cfg),
        comparison_delta_pp=round(raw_delta * 100, 4) if raw_delta is not None else None,
        comparison_balanced_delta_pp=round(balanced_delta * 100, 4) if balanced_delta is not None else None,
    )


def calculate_profile(user_id: int, events: Iterable[AttemptEvidence], *,
                      as_of: datetime, config: ScoringConfig = DEFAULT_CONFIG,
                      audit_completed_at: datetime | None = None) -> KnowledgeProfile:
    """Pure calculation. All evidence must belong to one user. No database/API side effects."""
    if type(user_id) is not int or user_id < 1:
        raise ValueError("user_id must be a positive integer")
    if not isinstance(config, ScoringConfig):
        raise TypeError("config must be ScoringConfig")
    as_of = utc(as_of)
    if audit_completed_at is not None:
        audit_completed_at = utc(audit_completed_at)
        if audit_completed_at > as_of:
            audit_completed_at = None
    latest = _latest_snapshots(user_id, events, as_of)
    evidence, exclusions = _collect(latest)
    policy = sha256(dumps({"model_version": VERSION, "config": asdict(config)}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return KnowledgeProfile(
        user_id, as_of, VERSION, policy,
        tuple(_calculate_skill(s, evidence[s], exclusions[s], as_of, config, audit_completed_at) for s in SKILLS),
        audit_completed_at,
    )
