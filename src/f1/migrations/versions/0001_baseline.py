"""Baseline: the schema as it stood when migrations were introduced.

The SQL is idempotent, so this also upgrades databases created by the old
docker init script without needing `alembic stamp`. Do not edit it: put schema
changes in a new revision (`alembic revision -m "..."`).

Revision ID: 0001_baseline
Revises:
Create Date: 2026-12-17
"""

from pathlib import Path

from alembic import op

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    sql = Path(__file__).with_suffix(".sql").read_text(encoding="utf-8")
    op.get_bind().exec_driver_sql(sql)


def downgrade() -> None:
    raise NotImplementedError("The baseline revision cannot be downgraded.")
