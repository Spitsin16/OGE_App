"""Preserve original audit reservations and extend them to paid periods."""

import sqlalchemy as sa

from alembic import op

revision = "d9c73d3021af"
down_revision = "f169a8107ae4"
branch_labels = None
depends_on = None

TABLE = "ai_check_reservations"
JOBS = ("speech_recognition_jobs", "oral_assessments")


def upgrade() -> None:
    # PostgreSQL keeps the original foreign keys and reservation IDs on rename.
    op.rename_table("audit_ai_checks", TABLE)
    op.alter_column(TABLE, "audit_id", nullable=True)
    op.add_column(
        TABLE,
        sa.Column(
            "subscription_id", sa.BigInteger(), sa.ForeignKey("subscriptions.id")
        ),
    )
    op.add_column(
        TABLE,
        sa.Column(
            "training_item_id",
            sa.BigInteger(),
            sa.ForeignKey("training_items.id", ondelete="SET NULL"),
        ),
    )
    op.create_index("ix_ai_check_subscription", TABLE, ["subscription_id"])
    op.create_check_constraint(
        "ck_ai_check_period", TABLE, "(audit_id IS NULL) <> (subscription_id IS NULL)"
    )
    op.create_check_constraint(
        "ck_ai_check_format",
        TABLE,
        "(exam_part = 'written' AND exam_number = 35) OR "
        "(exam_part = 'oral' AND exam_number BETWEEN 1 AND 3)",
    )
    for table in JOBS:
        op.alter_column(table, "audit_ai_check_id", new_column_name="ai_check_id")
        op.execute(
            f"UPDATE {TABLE} AS r SET training_item_id = j.training_item_id FROM {table} AS j "
            "WHERE j.ai_check_id = r.id AND j.training_item_id IS NOT NULL AND r.status = 'pending'"
        )
    op.create_unique_constraint(
        "uq_ai_check_training_item", TABLE, ["training_item_id"]
    )


def downgrade() -> None:
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM ai_check_reservations WHERE subscription_id IS NOT NULL)"
        )
    ):
        raise RuntimeError("Cannot downgrade while paid AI reservations exist")
    for table in JOBS:
        op.alter_column(table, "ai_check_id", new_column_name="audit_ai_check_id")
    op.drop_constraint("ck_ai_check_format", TABLE)
    op.drop_constraint("ck_ai_check_period", TABLE)
    op.drop_column(TABLE, "training_item_id")
    op.drop_column(TABLE, "subscription_id")
    op.alter_column(TABLE, "audit_id", nullable=False)
    op.rename_table(TABLE, "audit_ai_checks")
