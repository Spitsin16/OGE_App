"""Versioned, replaceable MVP scoring policy; not empirically calibrated."""
from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Final

VERSION: Final = "2.3.0"

@dataclass(frozen=True, slots=True)
class TaskSpec:
    numbers: tuple[int, ...]
    positions: int
    ai: bool = False
    criteria: tuple[int, ...] = ()

    @property
    def max_score(self) -> int:
        return sum(self.criteria) if self.criteria else self.positions

TASK_SPECS = MappingProxyType({
    "listening_1_4": TaskSpec((1, 2, 3, 4), 1),
    "listening_5": TaskSpec((5,), 5),
    "listening_6_11": TaskSpec(tuple(range(6, 12)), 1),
    "reading_12": TaskSpec((12,), 6),
    "reading_13_19": TaskSpec(tuple(range(13, 20)), 1),
    "grammar_20_28": TaskSpec(tuple(range(20, 29)), 1),
    "word_formation_29_34": TaskSpec(tuple(range(29, 35)), 1),
    "writing_35": TaskSpec((35,), 0, True, (3, 2, 3, 2)),
    "speaking_1": TaskSpec((36,), 0, True, (2,)),
    "speaking_2": TaskSpec((37,), 6, True),
    "speaking_3": TaskSpec((38,), 0, True, (3, 2, 2)),
})
SKILLS = tuple(TASK_SPECS)
ORAL_ALIASES = MappingProxyType({"speaking_1": 1, "speaking_2": 2, "speaking_3": 3})
MODES = frozenset({"audit", "daily", "training", "free_practice", "mock_exam"})


@dataclass(frozen=True, slots=True)
class ScoringConfig:
    half_life_days: float = 45.0
    effective_tasks_target: float = 12.0
    dependent_group_cap: float = 2.0
    daily_cap: float = 4.0
    min_days: int = 4
    min_groups: int = 6
    min_span_days: int = 7
    recent_days: int = 14
    diversity_window_days: int = 90
    min_recent_days: int = 2
    # Minimum preliminary evidence, less strict than mastery requirements.
    diagnostic_min_effective_tasks: float = 3.0
    diagnostic_min_groups: int = 2
    diagnostic_progress_delta: float = 0.05
    mastery_accuracy: float = 0.85
    mastery_recent_accuracy: float = 0.80
    mastery_stability: float = 0.80
    min_trend_days: int = 4
    min_stability_days: int = 3
    recurring_error_groups: int = 2
    # Fixed versioned calendar: not client-controlled; UTC+3 for the Russian MVP.
    study_day_utc_offset_hours: int = 3
    # Freshness measures the age of the evidence, not knowledge retention.
    freshness_half_life_days: float = 30.0
    # A threshold crossing alone is not material disagreement.
    diagnostic_disagreement_delta: float = 0.05

    def __post_init__(self):
        for name in ("half_life_days", "effective_tasks_target", "dependent_group_cap", "daily_cap", "diagnostic_min_effective_tasks", "freshness_half_life_days"):
            v = getattr(self, name)
            if type(v) not in (int, float) or not isfinite(v) or v <= 0:
                raise ValueError(f"{name} must be finite and positive")
        for name in ("min_days", "min_groups", "min_span_days", "recent_days", "diversity_window_days", "min_recent_days",
                     "min_trend_days", "min_stability_days", "recurring_error_groups", "diagnostic_min_groups"):
            v = getattr(self, name)
            if type(v) is not int or v < 1:
                raise ValueError(f"{name} must be a positive integer")
        if self.diversity_window_days < self.recent_days or self.diversity_window_days < self.min_span_days:
            raise ValueError("diversity window too short")
        if self.diagnostic_min_groups < 2 or self.diagnostic_min_effective_tasks < 2:
            raise ValueError("diagnostic signal requires multiple independent observations")
        if self.diagnostic_min_groups > self.min_groups or self.diagnostic_min_effective_tasks > self.effective_tasks_target:
            raise ValueError("preliminary diagnostic thresholds cannot exceed mastery thresholds")
        if self.min_days < 2 or self.min_span_days < 1 or self.min_recent_days < 2:
            raise ValueError("mastery requires spaced evidence")
        if self.min_trend_days < 4 or self.min_stability_days < 2 or self.recurring_error_groups < 2:
            raise ValueError("trend/stability/recurring errors require independent observations")
        for name in ("diagnostic_progress_delta", "diagnostic_disagreement_delta"):
            v = getattr(self, name)
            if type(v) not in (int, float) or not isfinite(v) or not 0 < v <= 1:
                raise ValueError(f"{name} must be in (0, 1]")
        for name in ("mastery_accuracy", "mastery_recent_accuracy", "mastery_stability"):
            v = getattr(self, name)
            if type(v) not in (int, float) or not isfinite(v) or not 0 <= v <= 1:
                raise ValueError(f"{name} must be in [0, 1]")
        if (type(self.study_day_utc_offset_hours) is not int or
                not -12 <= self.study_day_utc_offset_hours <= 14):
            raise ValueError("invalid study day offset")

DEFAULT_CONFIG = ScoringConfig()
