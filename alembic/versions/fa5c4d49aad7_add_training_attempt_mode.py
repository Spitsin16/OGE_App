"""Add training attempt mode

Revision ID: fa5c4d49aad7
Revises: 9b656d7f8161
Create Date: 2026-12-08 16:19:36.943788

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'fa5c4d49aad7'
down_revision: Union[str, Sequence[str], None] = '9b656d7f8161'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("attempt_mode", "task_attempts", type_="check")
    op.create_check_constraint(
        "attempt_mode", "task_attempts",
        "mode IN ('free_practice', 'daily', 'audit', 'mock_exam', 'training')",
    )
    op.execute(
        """UPDATE task_attempts SET mode = 'training'
        WHERE training_item_id IS NOT NULL AND mode = 'free_practice'"""
    )


def downgrade() -> None:
    op.execute("UPDATE task_attempts SET mode = 'free_practice' WHERE mode = 'training'")
    op.drop_constraint("attempt_mode", "task_attempts", type_="check")
    op.create_check_constraint(
        "attempt_mode", "task_attempts",
        "mode IN ('free_practice', 'daily', 'audit', 'mock_exam')",
    )
