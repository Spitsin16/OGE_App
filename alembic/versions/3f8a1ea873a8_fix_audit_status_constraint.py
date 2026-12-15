"""Fix audit status constraint

Revision ID: 3f8a1ea873a8
Revises: 3fe1ff49a78c
Create Date: 2026-12-15 18:45:23.389748

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '3f8a1ea873a8'
down_revision: Union[str, Sequence[str], None] = '3fe1ff49a78c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Repair databases where the previous migration ran before it was filled."""
    op.execute("UPDATE audits SET status = 'in_progress' WHERE status = 'in progress'")
    constraints = sa.inspect(op.get_bind()).get_check_constraints("audits")
    if not any(item["name"] == "ck_audits_status" for item in constraints):
        op.create_check_constraint(
            "ck_audits_status", "audits",
            "status IN ('in_progress', 'waiting_for_answer', 'completed')",
        )


def downgrade() -> None:
    """The preceding revision also defines the constraint; keep it in place."""
    pass
