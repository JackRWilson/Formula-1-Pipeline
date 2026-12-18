"""imola 2020 practice is practice_1

Revision ID: 63f8e333b416
Revises: 0001_baseline
Create Date: 2026-12-17 19:37:09.749488
"""

from alembic import op

# Imola 2020 had a single practice session (F1 site URL "practice/0"). It used to
# be stored as practice_3; FastF1-based tables call it practice_1, so align them.
SQL = """
update formula_one.practice_result
set session_type = '{new}'
where race_id = 'Emilia-Romagna_2020' and session_type = '{old}'
"""


revision = "63f8e333b416"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(SQL.format(old="practice_3", new="practice_1"))


def downgrade() -> None:
    op.execute(SQL.format(old="practice_1", new="practice_3"))
