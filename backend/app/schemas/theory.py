from pathlib import Path
from typing import Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    field_validator,
    model_validator,
)

from backend.app.scoring.config import TASK_SPECS

THEORY_CATALOG_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "theory_lessons.json"
)


class TheoryLesson(BaseModel):
    model_config = ConfigDict(
        extra="forbid", frozen=True, strict=True, str_strip_whitespace=True
    )

    id: str = Field(max_length=100, pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")
    task_type: str
    position: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=120)
    estimated_minutes: int = Field(ge=1, le=12)
    content_markdown: str = Field(min_length=1)

    @field_validator("task_type")
    @classmethod
    def validate_task_type(cls, value: str) -> str:
        if value not in TASK_SPECS:
            raise ValueError(f"Unknown theory task type: {value}")
        return value

    @model_validator(mode="after")
    def validate_id_prefix(self) -> Self:
        if not self.id.startswith(f"{self.task_type}."):
            raise ValueError("Lesson ID must start with its task type")
        return self


THEORY_LESSONS = TypeAdapter(tuple[TheoryLesson, ...])


def load_theory_lessons(path: Path = THEORY_CATALOG_PATH) -> tuple[TheoryLesson, ...]:
    lessons = THEORY_LESSONS.validate_json(path.read_bytes())
    if len({lesson.id for lesson in lessons}) != len(lessons):
        raise ValueError("Duplicate theory lesson ID")
    if len({(lesson.task_type, lesson.position) for lesson in lessons}) != len(lessons):
        raise ValueError("Duplicate lesson position in a theory task type")
    return lessons
