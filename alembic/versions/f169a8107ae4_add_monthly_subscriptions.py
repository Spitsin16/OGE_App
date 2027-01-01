"""Store confirmed monthly Premium periods and payment replays."""

import sqlalchemy as sa

from alembic import op

revision = "f169a8107ae4"
down_revision = "d60c371c854a"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "subscriptions",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column(
            "user_id", sa.BigInteger(), sa.ForeignKey("users.id"), nullable=False
        ),
        sa.Column("payment_id", sa.String(255), nullable=False),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ends_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("anchor_day", sa.SmallInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("payment_id", name="uq_subscriptions_payment_id"),
        sa.CheckConstraint(
            "btrim(payment_id) <> ''", name="ck_subscriptions_payment_id"
        ),
        sa.CheckConstraint("ends_at > starts_at", name="ck_subscriptions_period"),
        sa.CheckConstraint(
            "anchor_day BETWEEN 1 AND 31", name="ck_subscriptions_anchor_day"
        ),
    )
    op.create_index(
        "ix_subscriptions_user_period",
        "subscriptions",
        ["user_id", "starts_at", "ends_at"],
    )
    op.create_index(
        "uq_subscriptions_user_start",
        "subscriptions",
        ["user_id", "starts_at"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM subscriptions)")):
        raise RuntimeError("Archive subscription history before removing subscriptions")
    op.drop_table("subscriptions")
