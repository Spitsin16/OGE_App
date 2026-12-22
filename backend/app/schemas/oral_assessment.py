from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class InterviewQuestionResult(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    question: str = Field(min_length=1, max_length=1000)
    score: int = Field(ge=0, le=1)
    explanation: str = Field(min_length=1, max_length=2000)


class InterviewEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    questions: list[InterviewQuestionResult] = Field(min_length=6, max_length=6)


class LanguageError(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    original: str = Field(min_length=1, max_length=500)
    correction: str = Field(min_length=1, max_length=500)
    explanation: str = Field(min_length=1, max_length=1000)
    severity: Literal["minor", "major"]


class MonologueEvaluation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    k1: int = Field(ge=0, le=3)
    k1_explanation: str = Field(min_length=1, max_length=2000)
    introduction: str = Field(max_length=1000)
    conclusion: str = Field(max_length=1000)
    logic_errors: list[str] = Field(max_length=20)
    language_errors: list[LanguageError] = Field(max_length=30)


class OralAssessmentResponse(BaseModel):
    id: int
    task_id: int
    exam_task_id: int
    training_item_id: int | None
    exam_number: Literal[2, 3]
    status: Literal["pending", "completed", "failed", "needs_retry", "cancelled"]
    result: dict | None
    is_final: bool = False
    message: str
