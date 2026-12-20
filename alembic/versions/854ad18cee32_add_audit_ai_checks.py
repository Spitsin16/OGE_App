"""Add audit AI check reservations."""
import sqlalchemy as sa
from alembic import op

revision = "854ad18cee32"
down_revision = "858a22b2c90e"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_ai_checks",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("audit_id", sa.BigInteger(), sa.ForeignKey("audits.id"), nullable=False),
        sa.Column("exam_part", sa.String(20), nullable=False),
        sa.Column("exam_number", sa.SmallInteger(), nullable=False),
        sa.Column("status", sa.String(10), nullable=False),
        sa.UniqueConstraint("audit_id", "exam_part", "exam_number", name="uq_audit_ai_checks_slot"),
        sa.CheckConstraint("status IN ('pending', 'used')", name="ck_audit_ai_checks_status"),
    )


def downgrade() -> None:
    op.drop_table("audit_ai_checks")
