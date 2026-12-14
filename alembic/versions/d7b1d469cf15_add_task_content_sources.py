"""Record provenance and review data for imported tasks."""

from alembic import op
import sqlalchemy as sa

revision = "d7b1d469cf15"
down_revision = "b3f2a0a9c671"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "task_content_sources",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("task_id", sa.BigInteger(), sa.ForeignKey("tasks.id"), unique=True, nullable=False),
        sa.Column("source", sa.String(50), nullable=False),
        sa.Column("external_id", sa.String(150), nullable=False),
        sa.Column("content_sha256", sa.String(64), nullable=False),
        sa.Column("review_data", sa.JSON(), nullable=False),
        sa.UniqueConstraint("source", "external_id", name="uq_task_content_source_external"),
    )


def downgrade():
    op.drop_table("task_content_sources")
