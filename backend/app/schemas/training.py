from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class CreateTrainingRequest(BaseModel):
    exam_task_ids: list[int]


class CreateAutomaticTrainingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    minutes: int = Field(strict=True, ge=1, le=180)


class TrainingItemResponse(BaseModel):
    id: int
    task_id: int
    exam_task_id: int
    position: int


class AutomaticTrainingResponse(BaseModel):
    id: int
    selection_mode: Literal["automatic"]
    planned_minutes: int
    estimated_minutes: int
    items: list[TrainingItemResponse]
