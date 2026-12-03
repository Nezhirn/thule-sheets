"""database connection kind

Revision ID: c1d2e3f4a5b6
Revises: b7c9e1f2a3d4
Create Date: 2026-12-03 23:05:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c1d2e3f4a5b6"
down_revision: str | None = "b7c9e1f2a3d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "db_connections",
        sa.Column("kind", sa.String(length=20), server_default="postgres", nullable=False),
    )


def downgrade() -> None:
    op.drop_column("db_connections", "kind")
