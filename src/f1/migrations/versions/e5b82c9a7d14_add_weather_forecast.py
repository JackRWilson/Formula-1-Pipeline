"""add weather forecasts

Revision ID: e5b82c9a7d14
Revises: d17a4be20c63
Create Date: 2026-12-27
"""

from alembic import op

revision = "e5b82c9a7d14"
down_revision = "d17a4be20c63"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every forecast is kept, not just the latest, to compare them with the real weather
    op.execute("""
        create table formula_one.weather_forecast (
            season_year smallint not null,
            round smallint not null check (round > 0),
            session_type text not null,
            forecast_at timestamptz not null,
            session_start timestamptz not null,
            rain_probability smallint check (rain_probability between 0 and 100),
            precipitation_mm numeric(6, 2),
            air_temp numeric(4, 1),
            wind_kmh numeric(5, 1),
            primary key (season_year, round, session_type, forecast_at)
        )
    """)


def downgrade() -> None:
    op.execute("drop table formula_one.weather_forecast")
