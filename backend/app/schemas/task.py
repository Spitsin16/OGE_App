from typing import Annotated

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

ActiveSeconds = Annotated[
    int,
    Field(
        strict=True,
        ge=1,
        le=10800,
        description="Active seconds for this exam number, excluding pauses and grading.",
    ),
]


def _parse_form_seconds(value: object) -> object:
    # Multipart fields arrive as text. Reject decimals such as "1.0".
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        return int(value)
    return value


FormActiveSeconds = Annotated[ActiveSeconds, BeforeValidator(_parse_form_seconds)]


class TaskOptionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_item_id: int | None
    position: int
    text: str 

class TaskItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    exam_task_id: int | None
    exam_number: int
    position: int
    prompt: str | None
    source_word: str | None

class TaskMaterialResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    material_type: str
    file_path: str | None
    text_content: str | None

class TaskResponse(BaseModel):
    id: int
    exam_part: str
    task_type: str
    instruction: str
    materials: list[TaskMaterialResponse]
    items: list[TaskItemResponse]
    options: list[TaskOptionResponse]
    exam_task_ids: list[int]

class TaskAnswerRequest(BaseModel):
    task_item_id: int
    answer: str


class TaskAnswerResponse(BaseModel):
    is_correct: bool

class TaskOneNumberRequest(BaseModel):
    task_id: int
    exam_task_id: int 

class ExamTaskResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    task_id: int
    exam_number: int
    exam_part: str
    task_type: str
    instruction: str
    materials: list[TaskMaterialResponse]
    items: list[TaskItemResponse]
    options: list[TaskOptionResponse]

class SubmitExamTaskRequest(BaseModel):
    task_id: int
    exam_task_id: int
    answers: list[TaskAnswerRequest]
    training_item_id: int | None = None
    audit_item_id: int | None = None
    daily_plan_task_id: int | None = None
    active_seconds: ActiveSeconds | None = None
