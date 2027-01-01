"""Immutable, validated attempt snapshots. Only trusted backend data belongs here."""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import StrEnum
from math import isfinite

from .config import MODES, ORAL_ALIASES, TASK_SPECS


class Status(StrEnum):
    GRADED = "graded"
    PENDING = "pending"
    SKIPPED = "skipped"
    TECHNICAL_FAILURE = "technical_failure"
    UNRELIABLE = "unreliable"


class Assistance(StrEnum):
    UNKNOWN = "unknown"
    INDEPENDENT = "independent"
    ASSISTED = "assisted"
    SOLUTION_SEEN = "solution_seen"


def _positive_id(value, name):
    if type(value) is not int or value <= 0:
        raise ValueError(f"{name} must be a positive integer")


def _key(value, name):
    if not isinstance(value, str) or not value.strip() or value != value.strip() or len(value) > 256:
        raise ValueError(f"invalid {name}")


def utc(value: datetime) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must be timezone aware")
    return value.astimezone(timezone.utc)


def _points(value, maximum):
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"score must be an integer in [0, {maximum}]")


@dataclass(frozen=True, slots=True)
class Position:
    """Only substantive, reliably graded positions; omitted/blank positions absent."""
    position: int
    score: int
    def __post_init__(self):
        _positive_id(self.position, "position")
        _points(self.score, 1)


@dataclass(frozen=True, slots=True)
class AttemptEvidence:
    user_id: int
    attempt_id: int
    task_id: int
    exam_number: int
    task_type: str
    content_key: str
    group_key: str
    submitted_at: datetime
    received_at: datetime
    mode: str = "free_practice"
    status: Status = Status.GRADED
    assistance: Assistance = Assistance.UNKNOWN
    revision: int = 1
    content_version: str = "1"
    positions: tuple[Position, ...] = ()
    criteria: tuple[int | None, ...] = ()
    error_tags: tuple[str, ...] = ()
    # Reserved metadata: no unvalidated speed or difficulty coefficient.
    duration_seconds: float | None = None
    difficulty: float | None = None
    substantive: bool = True
    # Gate zeros must not be passed as measured criterion scores.
    metadata: tuple[tuple[str, str], ...] = field(default=(), repr=False)
    # Trusted concept coverage, not inferred from a generic correct answer.
    assessed_tags: tuple[str, ...] = ()
    # True/False from actual AuditItem linkage, not from quotas or UI mode.
    # None lets standalone callers use the declared source mode.
    audit_observation: bool | None = None

    @property
    def belongs_to_audit(self) -> bool:
        return self.mode == "audit" if self.audit_observation is None else self.audit_observation

    def __post_init__(self):
        for name in ("user_id", "attempt_id", "task_id", "revision", "exam_number"):
            _positive_id(getattr(self, name), name)
        for name in ("content_key", "group_key", "content_version"):
            _key(getattr(self, name), name)
        if not isinstance(self.task_type, str) or self.task_type not in TASK_SPECS:
            raise ValueError("unknown task_type")
        spec = TASK_SPECS[self.task_type]
        number = self.exam_number
        if ORAL_ALIASES.get(self.task_type) == number:
            number += 35
            object.__setattr__(self, "exam_number", number)
        if number not in spec.numbers:
            raise ValueError("exam_number incompatible with task_type")
        if not isinstance(self.mode, str) or self.mode not in MODES:
            raise ValueError("unknown attempt mode")
        object.__setattr__(self, "status", Status(self.status))
        object.__setattr__(self, "assistance", Assistance(self.assistance))
        object.__setattr__(self, "submitted_at", utc(self.submitted_at))
        object.__setattr__(self, "received_at", utc(self.received_at))
        if self.received_at < self.submitted_at:
            raise ValueError("evaluation precedes submission")
        if self.audit_observation is not None and type(self.audit_observation) is not bool:
            raise ValueError("audit_observation must be bool or None")
        if type(self.substantive) is not bool:
            raise ValueError("substantive must be boolean")
        if not isinstance(self.positions, tuple) or not all(isinstance(p, Position) for p in self.positions):
            raise ValueError("positions must be an immutable tuple of Position")
        if not isinstance(self.criteria, tuple) or not isinstance(self.error_tags, tuple):
            raise ValueError("criteria and error_tags must be immutable tuples")
        if not isinstance(self.metadata, tuple) or not all(
            isinstance(p, tuple) and len(p) == 2 and all(isinstance(x, str) for x in p)
            for p in self.metadata
        ):
            raise ValueError("metadata must be an immutable tuple of string pairs")
        for name in ("error_tags", "assessed_tags"):
            tags = getattr(self, name)
            if not isinstance(tags, tuple):
                raise ValueError(f"{name} must be an immutable tuple")
            for tag in tags:
                _key(tag, name)
            if len(set(tags)) != len(tags):
                raise ValueError(f"duplicate {name}")
            object.__setattr__(self, name, tuple(sorted(tags)))
        for name, upper in (("duration_seconds", None), ("difficulty", 1.0)):
            v = getattr(self, name)
            if v is not None and (type(v) not in (int, float) or not isfinite(v) or v < 0 or
                                  (upper is not None and v > upper)):
                raise ValueError(f"invalid {name}")

        if self.status is not Status.GRADED:
            if self.positions or self.criteria or self.error_tags or self.assessed_tags:
                raise ValueError("non-final/unreliable records must not carry scored evidence")
            if self.status is Status.SKIPPED and self.substantive:
                raise ValueError("skipped attempt cannot be substantive")
            return
        if not self.substantive:
            raise ValueError("graded record requires substantive response")
        if spec.criteria:
            if self.positions or len(self.criteria) != len(spec.criteria):
                raise ValueError("incompatible criteria")
            gate = self.task_type in ("writing_35", "speaking_3")
            if any(v is None for v in self.criteria) and not (gate and self.criteria[0] == 0):
                raise ValueError("incomplete rubric; use pending/unreliable instead")
            for value, maximum in zip(self.criteria, spec.criteria):
                if value is not None:
                    _points(value, maximum)
        else:
            if self.criteria or not self.positions:
                raise ValueError("graded record requires measured positions")
            indexes = [p.position for p in self.positions]
            if len(set(indexes)) != len(indexes) or any(p > spec.positions for p in indexes):
                raise ValueError("duplicate/out-of-range position")
            object.__setattr__(self, "positions", tuple(sorted(self.positions, key=lambda p: p.position)))

    @property
    def spec(self):
        return TASK_SPECS[self.task_type]

    @property
    def measured_max(self) -> int:
        if self.status is not Status.GRADED:
            return 0
        if self.spec.criteria:
            return sum(m for v, m in zip(self.criteria, self.spec.criteria) if v is not None)
        return len(self.positions)

    @property
    def measured_score(self) -> int:
        if self.status is not Status.GRADED:
            return 0
        if self.spec.criteria:
            return sum(v for v in self.criteria if v is not None)
        return sum(p.score for p in self.positions)

    @property
    def accuracy(self) -> float | None:
        return self.measured_score / self.measured_max if self.measured_max else None

    @property
    def coverage(self) -> float:
        return self.measured_max / self.spec.max_score

    @property
    def official_score(self) -> int | None:
        """Local task score, not a forecast. Gate applies separately to mastery evidence."""
        if self.status is not Status.GRADED:
            return None
        if self.task_type in ("writing_35", "speaking_3") and self.criteria[0] == 0:
            return 0
        return self.measured_score

    @property
    def identity(self):
        """Fields which must not change in a later assessment revision."""
        return (self.user_id, self.attempt_id, self.task_id, self.exam_number,
                self.task_type, self.content_key, self.group_key, self.submitted_at,
                self.content_version, self.mode, self.assistance, self.substantive,
                self.duration_seconds, self.difficulty)
