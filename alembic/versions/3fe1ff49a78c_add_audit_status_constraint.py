"""Add audit status constraint

Revision ID: 3fe1ff49a78c
Revises: 1b13e85b861a
Create Date: 2026-12-15 18:43:15.598416

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3fe1ff49a78c'
down_revision: Union[str, Sequence[str], None] = '1b13e85b861a'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(
        "UPDATE audits SET status = 'in_progress' "
        "WHERE status = 'in progress'"
    )
    op.create_check_constraint(
        "ck_audits_status",
        "audits",
        "status IN ('in_progress', 'waiting_for_answer', 'completed')",
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_constraint("ck_audits_status", "audits", type_="check")
