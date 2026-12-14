"""Store interview questions and snapshots for oral assessment."""

import sqlalchemy as sa

from alembic import op

revision = "a813c347f905"
down_revision = "f2b83710b902"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "interview_questions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "exam_task_id",
            sa.BigInteger(),
            sa.ForeignKey("exam_tasks.id"),
            nullable=False,
        ),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("source_info", sa.JSON(), nullable=False),
        sa.UniqueConstraint(
            "exam_task_id", "position", name="uq_interview_question_position"
        ),
        sa.CheckConstraint(
            "position BETWEEN 1 AND 6", name="ck_interview_question_position"
        ),
    )
    op.add_column(
        "oral_assessments", sa.Column("questions_snapshot", sa.JSON(), nullable=True)
    )


def downgrade():
    op.drop_column("oral_assessments", "questions_snapshot")
    op.drop_table("interview_questions")
