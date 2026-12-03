from pydantic import BaseModel

class CreateTrainingRequest(BaseModel):
    exam_task_ids: list[int]
