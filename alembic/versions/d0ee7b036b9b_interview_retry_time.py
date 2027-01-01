"""Keep a fresh waiting period after interview audio is resubmitted."""

import sqlalchemy as sa

from alembic import op

revision = "d0ee7b036b9b"
down_revision = "b6e95c7a241f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "oral_assessments", sa.Column("last_retry_at", sa.DateTime(timezone=True))
    )


def downgrade() -> None:
    op.drop_column("oral_assessments", "last_retry_at")
