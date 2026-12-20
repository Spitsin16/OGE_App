"""Link oral assessment jobs to audit AI reservations."""
import sqlalchemy as sa
from alembic import op

revision = "15db7837f5e1"
down_revision = "854ad18cee32"
branch_labels = None
depends_on = None

TABLES = ("speech_recognition_jobs", "oral_assessments")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("audit_ai_check_id", sa.BigInteger(), nullable=True))
        op.create_foreign_key(
            f"fk_{table}_audit_ai_check", table, "audit_ai_checks",
            ["audit_ai_check_id"], ["id"], ondelete="SET NULL",
        )


def downgrade() -> None:
    for table in TABLES:
        op.drop_constraint(f"fk_{table}_audit_ai_check", table, type_="foreignkey")
        op.drop_column(table, "audit_ai_check_id")
