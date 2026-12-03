"""live collaboration journal, default workspace

Revision ID: d5f1a2b3c4e6
Revises: c41f7a9d2e10
Create Date: 2026-12-03 12:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d5f1a2b3c4e6"
down_revision: str | None = "c41f7a9d2e10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("default_workspace_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        "users_default_workspace_id_fkey",
        "users",
        "workspaces",
        ["default_workspace_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "workbooks",
        sa.Column("live_mode", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.add_column(
        "workbooks",
        sa.Column("op_rev", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )

    op.create_table(
        "workbook_ops",
        sa.Column("workbook_id", sa.UUID(), nullable=False),
        sa.Column("rev", sa.Integer(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("op", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["workbook_id"], ["workbooks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("workbook_id", "rev"),
    )


def downgrade() -> None:
    op.drop_table("workbook_ops")
    op.drop_column("workbooks", "op_rev")
    op.drop_column("workbooks", "live_mode")
    op.drop_constraint("users_default_workspace_id_fkey", "users", type_="foreignkey")
    op.drop_column("users", "default_workspace_id")
