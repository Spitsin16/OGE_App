"""Add preliminary oral assessments."""

import sqlalchemy as sa

from alembic import op

revision = "f2b83710b902"
down_revision = "a6c12e091382"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "oral_assessments",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "user_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column(
            "task_id", sa.BigInteger(), sa.ForeignKey("tasks.id"), nullable=False
        ),
        sa.Column(
            "exam_task_id",
            sa.BigInteger(),
            sa.ForeignKey("exam_tasks.id"),
            nullable=False,
        ),
        sa.Column(
            "training_item_id", sa.BigInteger(), sa.ForeignKey("training_items.id")
        ),
        sa.Column("exam_number", sa.SmallInteger(), nullable=False),
        sa.Column("task_text", sa.Text(), nullable=False),
        sa.Column("operation_ids", sa.JSON(), nullable=False),
        sa.Column("reference_operation_id", sa.String(128)),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("evaluation", sa.JSON()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade():
    op.drop_table("oral_assessments")
