"""Store an optional target grade and exam date on student profiles."""

import sqlalchemy as sa

from alembic import op

revision = "9aeffa2da13c"
down_revision = "d0ee7b036b9b"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "student_profiles", sa.Column("target_grade", sa.SmallInteger(), nullable=True)
    )
    op.add_column("student_profiles", sa.Column("exam_date", sa.Date(), nullable=True))
    op.create_check_constraint(
        "ck_student_profiles_target_grade",
        "student_profiles",
        "target_grade BETWEEN 3 AND 5",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_student_profiles_target_grade", "student_profiles", type_="check"
    )
    op.drop_column("student_profiles", "exam_date")
    op.drop_column("student_profiles", "target_grade")
