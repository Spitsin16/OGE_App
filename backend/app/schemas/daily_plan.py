from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from backend.app.schemas.theory import TheoryLesson


class StartDailyPlanRequest(BaseModel):
    minutes: Literal[15, 30, 60] = 30


class DailyTaskResponse(BaseModel):
    daily_plan_task_id: int | None = None
    task_id: int
    exam_task_id: int
    exam_number: int
    is_answered: bool = False


class DailyErrorResponse(BaseModel):
    task_id: int
    exam_task_id: int
    task_item_id: int
    answer: str
    correct_answers: list[str]


class DailyStepResponse(BaseModel):
    id: int | None = None
    kind: Literal["theory", "practice", "work_on_errors", "review"]
    minutes: int
    is_completed: bool = False
    lesson: TheoryLesson | None = None
    items: list[DailyTaskResponse] = Field(default_factory=list)
    errors: list[DailyErrorResponse] = Field(default_factory=list)


class DailyPlanResponse(BaseModel):
    id: int | None = None
    study_date: date
    status: Literal["preview", "in_progress", "completed"]
    budget_minutes: int
    estimated_minutes: int
    completed_steps: int
    steps: list[DailyStepResponse]
