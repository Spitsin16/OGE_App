"""Pure practice selection. No database or HTTP dependencies."""

from .policy import (
    COVERAGE_INTERVAL,
    DEFAULT_GOAL,
    PreparationGoal,
    TaskGroup,
    rank_groups,
    study_date,
)
from .selection import choose_groups

__all__ = [
    "COVERAGE_INTERVAL",
    "DEFAULT_GOAL",
    "PreparationGoal",
    "TaskGroup",
    "choose_groups",
    "rank_groups",
    "study_date",
]
