"""Save criterion scores and feedback for letter attempts."""

from alembic import op
import sqlalchemy as sa

revision = "b3f2a0a9c671"
down_revision = "fa5c4d49aad7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "letter_evaluations",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("exam_task_result_id", sa.BigInteger(), sa.ForeignKey("exam_task_results.id"), nullable=False, unique=True),
        sa.Column("k1", sa.SmallInteger(), nullable=False),
        sa.Column("k2", sa.SmallInteger(), nullable=False),
        sa.Column("k3", sa.SmallInteger(), nullable=False),
        sa.Column("k4", sa.SmallInteger(), nullable=False),
        sa.Column("feedback", sa.JSON(), nullable=False),
    )


def downgrade():
    op.drop_table("letter_evaluations")
