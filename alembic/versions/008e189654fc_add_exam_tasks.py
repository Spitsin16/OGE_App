"""Add exam tasks and link existing task items to them.

Revision ID: 008e189654fc
Revises: c72a19e4d613
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "008e189654fc"
down_revision: Union[str, Sequence[str], None] = "c72a19e4d613"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "exam_tasks",
        sa.Column("id", sa.BigInteger(), primary_key=True),
        sa.Column("task_id", sa.BigInteger(), sa.ForeignKey("tasks.id"), nullable=False),
        sa.Column("exam_number", sa.SmallInteger(), nullable=False),
        sa.UniqueConstraint("task_id", "exam_number"),
    )
    op.add_column("tasks_items", sa.Column("exam_task_id", sa.BigInteger(), nullable=True))
    op.create_foreign_key(
        "fk_tasks_items_exam_task_id", "tasks_items", "exam_tasks", ["exam_task_id"], ["id"]
    )
    op.execute("""
        INSERT INTO exam_tasks (task_id, exam_number)
        SELECT DISTINCT task_id, exam_number FROM tasks_items
    """)
    op.execute("""
        UPDATE tasks_items AS item
        SET exam_task_id = exam_task.id
        FROM exam_tasks AS exam_task
        WHERE item.task_id = exam_task.task_id
          AND item.exam_number = exam_task.exam_number
    """)


def downgrade() -> None:
    op.drop_constraint("fk_tasks_items_exam_task_id", "tasks_items", type_="foreignkey")
    op.drop_column("tasks_items", "exam_task_id")
    op.drop_table("exam_tasks")
