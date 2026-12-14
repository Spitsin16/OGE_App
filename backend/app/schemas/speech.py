from pydantic import BaseModel


class ReadingDifference(BaseModel):
    kind: str
    expected: str
    recognized: str


class ReadingAnalysisResponse(BaseModel):
    id: int
    task_id: int
    exam_task_id: int
    training_item_id: int | None
    status: str
    transcript: str | None
    differences: list[ReadingDifference] | None
    score: int | None = None
    score_basis: str | None = None
    max_score: int = 2
    is_final: bool = False
    message: str
