"""Track when an audit AI slot was reserved."""
import sqlalchemy as sa
from alembic import op

revision = "f3010e35cd57"
down_revision = "15db7837f5e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "audit_ai_checks",
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_column("audit_ai_checks", "created_at")
