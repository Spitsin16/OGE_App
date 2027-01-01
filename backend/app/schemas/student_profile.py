from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from backend.app.models.student_profile import EnglishLevel


class PlanningPreferences(BaseModel):
    target_grade: int | None = Field(default=None, strict=True, ge=3, le=5)
    exam_date: date | None = None

    @field_validator("exam_date", mode="before")
    @classmethod
    def validate_exam_date(cls, value: object) -> date | None:
        if value is None or type(value) is date:
            return value
        if isinstance(value, str):
            parsed = date.fromisoformat(value)
            if parsed.isoformat() == value:
                return parsed
        raise ValueError("Exam date must use YYYY-MM-DD")


class StudentProfileCreate(PlanningPreferences):
    first_name: str = Field(min_length=1, max_length=100)
    last_name: str = Field(min_length=1, max_length=100)
    school_grade: int = Field(ge=1, le=11)
    self_assessed_english_level: EnglishLevel


class StudentProfileUpdate(PlanningPreferences):
    first_name: str | None = Field(min_length=1, max_length=100, default=None)
    last_name: str | None = Field(min_length=1, max_length=100, default=None)
    school_grade: int | None = Field(ge=1, le=11, default=None)
    self_assessed_english_level: EnglishLevel | None = None


class StudentProfileResponse(StudentProfileCreate):
    user_id: int
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)
