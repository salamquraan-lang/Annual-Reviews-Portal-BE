"""Hire date: users.hire_date

Revision ID: 0008_hire_date
Revises: 0007_audit_log
Create Date: 2026-12-16

The column is empty for every existing user. An empty hire date counts as eligible (P16),
so nobody drops out of a cycle because of this migration.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_hire_date"
down_revision: str | None = "0007_audit_log"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("hire_date", sa.Date(), nullable=True))


def downgrade() -> None:
    op.drop_column("users", "hire_date")
