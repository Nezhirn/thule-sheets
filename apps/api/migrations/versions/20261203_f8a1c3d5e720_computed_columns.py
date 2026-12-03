"""computed columns of table sheets

Revision ID: f8a1c3d5e720
Revises: d5f1a2b3c4e6
Create Date: 2026-12-03 14:05:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "f8a1c3d5e720"
down_revision: str | None = "d5f1a2b3c4e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "table_computed_columns",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("schema", sa.String(length=120), nullable=False),
        sa.Column("table_name", sa.String(length=120), nullable=False),
        sa.Column("name", sa.String(length=63), nullable=False),
        sa.Column("formula", sa.String(length=2000), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("created_by", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["connection_id"], ["db_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("connection_id", "schema", "table_name", "name"),
    )
    op.create_index(
        "ix_table_computed_columns_target",
        "table_computed_columns",
        ["connection_id", "schema", "table_name"],
    )


def downgrade() -> None:
    op.drop_index("ix_table_computed_columns_target", table_name="table_computed_columns")
    op.drop_table("table_computed_columns")
