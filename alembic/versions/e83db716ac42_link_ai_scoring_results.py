"""Link AI assessments to scoring results and preserve grading provenance."""

import sqlalchemy as sa

from alembic import op

revision = "e83db716ac42"
down_revision = "f3010e35cd57"
branch_labels = None
depends_on = None

ORAL_TABLES = ("oral_assessments", "speech_recognition_jobs")


def upgrade() -> None:
    op.add_column(
        "letter_evaluations",
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "letter_evaluations",
        sa.Column("scoring_basis", sa.String(24), nullable=True),
    )
    for table in ORAL_TABLES:
        op.add_column(
            table, sa.Column("exam_task_result_id", sa.BigInteger(), nullable=True)
        )
        op.add_column(
            table,
            sa.Column("scoring_finished_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_foreign_key(
            f"fk_{table}_exam_task_result",
            table,
            "exam_task_results",
            ["exam_task_result_id"],
            ["id"],
        )
        op.create_unique_constraint(
            f"uq_{table}_exam_task_result",
            table,
            ["exam_task_result_id"],
        )


def downgrade() -> None:
    for table in reversed(ORAL_TABLES):
        op.drop_constraint(f"uq_{table}_exam_task_result", table, type_="unique")
        op.drop_constraint(f"fk_{table}_exam_task_result", table, type_="foreignkey")
        op.drop_column(table, "scoring_finished_at")
        op.drop_column(table, "exam_task_result_id")
    op.drop_column("letter_evaluations", "scoring_basis")
    op.drop_column("letter_evaluations", "submitted_at")
