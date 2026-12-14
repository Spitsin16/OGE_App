"""Store preliminary reading recognition jobs."""

import sqlalchemy as sa

from alembic import op

revision = "a6c12e091382"
down_revision = "d7b1d469cf15"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "speech_recognition_jobs",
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
        sa.Column("operation_id", sa.String(128), unique=True, nullable=False),
        sa.Column("reference_text", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("transcript", sa.Text()),
        sa.Column("differences", sa.JSON()),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )


def downgrade():
    op.drop_table("speech_recognition_jobs")
