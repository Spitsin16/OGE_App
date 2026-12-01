from backend.app.database import Base
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy import Integer, BigInteger, ForeignKey, SmallInteger, Enum, DateTime, func, UniqueConstraint

from datetime import datetime
from enum import StrEnum

class TrainingSelectionMode(StrEnum):
    manual = "manual"
    automatic = "automatic"

class Training(Base):

    __tablename__ = "trainings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"))

    selection_mode: Mapped[TrainingSelectionMode] = mapped_column(
        Enum(
            TrainingSelectionMode,
            name="training_selection_mode",
            native_enum=False,
            create_constraint=True,
        ),
        nullable=False,
    )

    planned_minutes: Mapped[int | None] = mapped_column(SmallInteger, nullable = True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True),nullable=True)

class TrainingItem(Base):
    __tablename__ = "training_items"

    __table_args__ = (
        UniqueConstraint("training_id", "position"),
    )

    id: Mapped[int] = mapped_column(
        BigInteger,
        primary_key=True,
    )

    training_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("trainings.id"),
        nullable=False,
    )

    exam_task_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("exam_tasks.id"),
        nullable=False,
    )

    position: Mapped[int] = mapped_column(
        SmallInteger,
        nullable=False,
    )

