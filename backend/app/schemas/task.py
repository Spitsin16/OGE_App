from pydantic import BaseModel
from pydantic import ConfigDict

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
