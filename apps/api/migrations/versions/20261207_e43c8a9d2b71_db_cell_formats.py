"""Store PostgreSQL table cell formats in the service database.

Revision ID: e43c8a9d2b71
Revises: c41f7a9d2e10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e43c8a9d2b71"
down_revision: str | None = "c41f7a9d2e10"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "db_cell_formats",
        sa.Column("connection_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("schema_name", sa.String(128), nullable=False),
        sa.Column("table_name", sa.String(128), nullable=False),
        sa.Column("row_key", sa.String(64), nullable=False),
        sa.Column("column_name", sa.String(128), nullable=False),
        sa.Column("style", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(["connection_id"], ["db_connections.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint(
            "connection_id", "user_id", "schema_name", "table_name", "row_key", "column_name"
        ),
    )
    op.create_index("ix_db_cell_formats_user_id", "db_cell_formats", ["user_id"])


def downgrade() -> None:
    op.drop_table("db_cell_formats")
