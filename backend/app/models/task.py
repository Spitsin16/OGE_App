from sqlalchemy import (
    JSON,
    BigInteger,
    CheckConstraint,
    ForeignKey,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from backend.app.database import Base


class Task(Base):

    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    exam_part: Mapped[str] = mapped_column(String(20))
    task_type: Mapped[str] = mapped_column(String(50), nullable=False)
    instruction: Mapped[str] = mapped_column(Text, nullable=False)
    fipi_group_id: Mapped[str | None] = mapped_column(String(6), nullable = True) 

class TaskMaterial(Base):

    __tablename__ = "task_materials"
    __table_args__ = (
        CheckConstraint("duration_seconds > 0", name="ck_task_materials_positive_duration"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tasks.id"))
    material_type: Mapped[str] = mapped_column(String(20))
    file_path: Mapped[str | None] = mapped_column(String(500), nullable=True)
    text_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)

class TaskItem(Base):

    __tablename__ = "tasks_items"

    __table_args__ = (UniqueConstraint("task_id", "position"),)


    id: Mapped[int] = mapped_column(BigInteger,primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger,ForeignKey("tasks.id"))
    exam_number: Mapped[int] = mapped_column(SmallInteger)
    position: Mapped[int] = mapped_column(SmallInteger)
    prompt: Mapped[str | None] = mapped_column(Text)
    source_word: Mapped[str | None] = mapped_column(Text, nullable=True)
    correct_answers: Mapped[list[str] | None] = mapped_column(ARRAY(Text))
    fipi_question_id: Mapped[str | None] = mapped_column(String(6))
    exam_task_id: Mapped[int | None] = mapped_column(BigInteger,ForeignKey("exam_tasks.id"),nullable=True)

class TaskOption(Base):
    __tablename__ = "task_options"

    id: Mapped[int] = mapped_column(BigInteger,primary_key=True)

    task_id: Mapped[int] = mapped_column(BigInteger,ForeignKey("tasks.id"))

    task_item_id: Mapped[int | None] = mapped_column(BigInteger,ForeignKey("tasks_items.id"))

    position: Mapped[int] = mapped_column(SmallInteger)

    text: Mapped[str] = mapped_column(Text)

class ExamTask(Base):
    __tablename__ = "exam_tasks"

    __table_args__ = (
        UniqueConstraint("task_id", "exam_number"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("tasks.id"),
        nullable=False,
    )

    exam_number: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
    )

class TaskContentSource(Base):
    __tablename__ = "task_content_sources"
    __table_args__ = (UniqueConstraint("source", "external_id", name="uq_task_content_source_external"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    task_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("tasks.id"), unique=True, nullable=False)
    source: Mapped[str] = mapped_column(String(50), nullable=False)
    external_id: Mapped[str] = mapped_column(String(150), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    review_data: Mapped[dict] = mapped_column(JSON, nullable=False)
