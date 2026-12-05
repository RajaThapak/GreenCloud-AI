"""persist workload submission and approval workflow fields

Revision ID: d9e4f2a6b1c7
Revises: c8f1a2d3e4b5
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d9e4f2a6b1c7"
down_revision: Union[str, Sequence[str], None] = "c8f1a2d3e4b5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "workload",
        sa.Column("description", sa.String(length=2000), nullable=False, server_default=""),
    )
    op.add_column(
        "workload",
        sa.Column("priority", sa.String(length=12), nullable=False, server_default="Normal"),
    )
    op.add_column(
        "workload",
        sa.Column("max_execution_cost", sa.Float(), nullable=True),
    )
    op.add_column(
        "workload",
        sa.Column("interruption_tolerance", sa.String(length=10), nullable=False, server_default="Medium"),
    )
    op.add_column("workload", sa.Column("preferred_region", sa.String(length=20), nullable=True))
    op.add_column("workload", sa.Column("approved_at", sa.DateTime(), nullable=True))
    op.add_column(
        "workload",
        sa.Column("approved_by", sa.Integer(), sa.ForeignKey("app_user.id"), nullable=True),
    )
    op.add_column("workload", sa.Column("rejected_at", sa.DateTime(), nullable=True))
    op.add_column(
        "workload",
        sa.Column("rejected_by", sa.Integer(), sa.ForeignKey("app_user.id"), nullable=True),
    )
    op.add_column("workload", sa.Column("rejection_reason", sa.String(length=1000), nullable=True))
    op.add_column("workload", sa.Column("idempotency_key", sa.String(length=100), nullable=True))
    op.create_unique_constraint(
        "uq_workload_user_idempotency", "workload", ["user_id", "idempotency_key"]
    )
    op.alter_column("workload", "description", server_default=None)
    op.alter_column("workload", "priority", server_default=None)
    op.alter_column("workload", "interruption_tolerance", server_default=None)


def downgrade() -> None:
    op.drop_constraint("uq_workload_user_idempotency", "workload", type_="unique")
    op.drop_column("workload", "idempotency_key")
    op.drop_column("workload", "rejection_reason")
    op.drop_column("workload", "rejected_by")
    op.drop_column("workload", "rejected_at")
    op.drop_column("workload", "approved_by")
    op.drop_column("workload", "approved_at")
    op.drop_column("workload", "interruption_tolerance")
    op.drop_column("workload", "preferred_region")
    op.drop_column("workload", "max_execution_cost")
    op.drop_column("workload", "priority")
    op.drop_column("workload", "description")
