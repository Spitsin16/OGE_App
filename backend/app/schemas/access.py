from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, computed_field


class AccessMode(StrEnum):
    free = "free"
    audit = "audit"
    premium = "premium"


class FeatureAccess(BaseModel):
    daily_plan: bool
    ai_tasks: bool
    adaptive_training: bool
    detailed_analytics: bool
    mistake_review: bool
    explanations: bool


class CheckQuota(BaseModel):
    limit: int
    used: int = 0
    pending: int = 0

    @computed_field
    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used - self.pending)


class AiQuotas(BaseModel):
    letter: CheckQuota
    reading: CheckQuota
    interview: CheckQuota
    monologue: CheckQuota


class AccessResponse(BaseModel):
    mode: AccessMode
    ends_at: datetime | None
    features: FeatureAccess
    ai_checks: AiQuotas
