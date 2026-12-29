"""Write the JSON files the website in site/ reads.

    python src/f1/export_site.py

index.json lists the seasons, <season>.json has the schedule with podiums, and
<season>/<round>.json has one race's predictions and results. accuracy.json compares
those, retention.json has the chances of drivers keeping their seat and pipeline.json
the state of the pipeline.
"""

import argparse
import json
import logging
import shutil
import sys
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from statistics import median

from sqlalchemy import text
from sqlalchemy.engine import Connection

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from f1.helpers.constants import (
    FASTF1_EVENT_TABLE,
    FASTF1_SESSION_TABLE,
    FORECAST_TABLE,
)
from f1.lineup import load_lineup
from f1.pipeline_status import build_pipeline_page
from f1.predictions.accuracy import build_accuracy_page
from f1.predictions.incidents import add_expectations, load_incidents
from f1.retention.data import (
    add_contracts,
    add_lineup,
    load_retention_dataset,
    newcomers,
)
from f1.retention.model import build_retention_page

logger = logging.getLogger(__name__)

SITE_DATA_PATH = SRC_ROOT.parent / "site" / "data"

# An upcoming round has no race row yet: use the circuit last raced at its location.
# Rounds read from the F1 site's calendar have no format and a plain country name
# ("Australia Grand Prix"), so they also take over that race's name.
RACES = f"""
    with session_days as (
        -- the timezone is text such as UTC+11:00, or just UTC
        select season_year, round_number,
            min(session_start_utc at time zone 'utc' + coalesce(
                nullif(replace(session_timezone, 'UTC', ''), ''), '0')::interval
            )::date as first_day
        from {FASTF1_SESSION_TABLE}
        group by season_year, round_number
    ),
    events as (
        select e.season_year as season, e.round_number as round, e.event_name as name,
            e.event_format, e.location, r.circuit_id,
            coalesce(r.race_date, (e.event_date at time zone 'utc')::date) as date,
            s.first_day
        from {FASTF1_EVENT_TABLE} e
        left join session_days s using (season_year, round_number)
        left join formula_one.race r
            on r.season_year = e.season_year and r.round = e.round_number
    )
    select e.season, e.round, e.date,
        -- session times come later than the calendar: assume the usual three days
        coalesce(e.first_day, e.date - 2) as start,
        case when e.event_format is null then coalesce(last_race.name, e.name)
            else e.name end as name,
        c.circuit_name as circuit,
        coalesce(l.city, e.location) as city, l.country
    from events e
    left join lateral (
        select p.name, p.circuit_id from events p
        where p.location = e.location and p.circuit_id is not null
        order by p.season desc, p.round desc limit 1
    ) last_race on true
    left join formula_one.circuit c
        on c.circuit_id = coalesce(e.circuit_id, last_race.circuit_id)
    left join formula_one.location l using (location_id)
    order by e.season, e.round
"""

# Each query's extra columns are the ones the site shows for that kind of session
RESULTS = [
    f"""
    select r.season_year as season, r.round, x.session_type as session,
        x.{position} as position, {status} as status,
        d.first_name as first, d.last_name as last, c.constructor_name as team,
        {columns}
    from formula_one.{table} x
    join formula_one.race r using (race_id)
    join formula_one.driver d using (driver_id)
    left join formula_one.constructor c using (constructor_id)
    order by season, round, session, position nulls last,
        coalesce({status} = 'DNS', false), last
    """
    for table, position, status, columns in (
        (
            "race_result",
            "finish_position",
            "x.result_status",
            (
                "x.starting_position as grid, x.laps_completed as laps, "
                "x.fastest_lap_seconds::float as fastest, x.points::float as points"
            ),
        ),
        (
            "qualifying_result",
            "qualifying_position",
            "x.qualifying_status",
            (
                "x.q1_seconds::float as q1, x.q2_seconds::float as q2, "
                "x.q3_seconds::float as q3"
            ),
        ),
        (
            "practice_result",
            "session_position",
            "null::text",
            "x.best_lap_seconds::float as best, x.lap_count as laps",
        ),
    )
]

PREDICTIONS = """
    select p.season_year as season, p.round, p.session_type as session, p.stage,
        p.predicted_position as position, p.is_backtest,
        d.first_name as first, d.last_name as last, c.constructor_name as team,
        p.win_probability::float as win, p.podium_probability::float as podium,
        p.top10_probability::float as top10, p.dnf_probability::float as dnf
    from formula_one.prediction p
    join formula_one.driver d using (driver_id)
    left join formula_one.constructor c using (constructor_id)
    order by season, round, session, stage, position
"""

# The newest forecast of each session
FORECASTS = f"""
    select distinct on (season_year, round, session_type)
        season_year as season, round, session_type as session, session_start as start,
        rain_probability as rain, air_temp::float as temp, wind_kmh::float as wind
    from {FORECAST_TABLE}
    order by season_year, round, session_type, forecast_at desc
"""


def build_seasons(
    races: list[dict],
    results: list[dict],
    predictions: list[dict],
    forecasts: Sequence[dict] = (),
) -> dict[int, list[dict]]:
    """Races per season, with their results, predictions and forecasts attached."""
    by_race = defaultdict(lambda: defaultdict(list))
    for row in results:
        row = dict(row)
        key = (row.pop("season"), row.pop("round"))
        by_race[key][row.pop("session")].append(row)

    predicted = defaultdict(lambda: defaultdict(dict))
    backtests = set()
    for row in predictions:
        row = dict(row)
        key = (row.pop("season"), row.pop("round"))
        if row.pop("is_backtest"):
            backtests.add(key)
        stages = predicted[key][row.pop("session")]
        stages.setdefault(row.pop("stage"), []).append(row)

    weather = defaultdict(list)
    for row in sorted(forecasts, key=lambda row: row["start"]):
        row = dict(row)
        weather[(row.pop("season"), row.pop("round"))].append(row)

    seasons = defaultdict(list)
    for race in races:
        key = (race["season"], race["round"])
        seasons[race["season"]].append(
            {
                **race,
                **{
                    day: race[day].isoformat() if race[day] else None
                    for day in ("start", "date")
                },
                "results": by_race[key],
                "predictions": predicted[key],
                "is_backtest": key in backtests,
                "forecast": weather[key],
            }
        )
    return dict(seasons)


def write_site_data(seasons: dict[int, list[dict]], path: Path) -> None:
    laps: dict[str, float] = {}  # the latest typical lap time at each circuit
    for season, races in sorted(seasons.items()):
        # Rounds can disappear from a calendar, so rebuild the season's folder
        shutil.rmtree(path / str(season), ignore_errors=True)
        schedule = []
        for race in races:
            _write(path / str(season) / f"{race['round']}.json", race)
            shown = ("round", "name", "start", "date", "circuit", "city")
            card = {k: race[k] for k in shown}
            card["podium"] = [
                {k: row[k] for k in ("position", "first", "last", "team")}
                for row in race["results"].get("race", [])[:3]
            ]
            fastest = [
                row["fastest"]
                for row in race["results"].get("race", [])
                if row.get("fastest")
            ]
            if fastest:
                laps[race["circuit"]] = round(median(fastest), 1)
            card["lap"] = laps.get(race["circuit"])
            card["has_prediction"] = bool(race["predictions"])
            schedule.append(card)
        _write(path / f"{season}.json", schedule)


def export_site(conn: Connection, path: Path = SITE_DATA_PATH) -> None:
    def read(query: str) -> list[dict]:
        return [dict(row) for row in conn.execute(text(query)).mappings()]

    races, predictions = read(RACES), read(PREDICTIONS)
    results = [row for query in RESULTS for row in read(query)]
    seasons = build_seasons(races, results, predictions, read(FORECASTS))
    add_expectations(seasons, *load_incidents(conn))
    write_site_data(seasons, path)
    _write(path / "accuracy.json", build_accuracy_page(seasons))
    lineup = load_lineup(conn)
    retention = add_lineup(add_contracts(load_retention_dataset(conn)), lineup)
    page = build_retention_page(retention)
    page["newcomers"] = newcomers(retention, lineup)
    _write(path / "retention.json", page)
    _write(path / "pipeline.json", build_pipeline_page(conn, races))
    generated = datetime.now(UTC).isoformat(timespec="seconds")
    _write(path / "index.json", {"seasons": sorted(seasons), "generated": generated})
    logger.info("Wrote %d races of %d seasons to %s", len(races), len(seasons), path)


def _write(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            content,
            ensure_ascii=False,
            separators=(",", ":"),
            default=datetime.isoformat,
        ),
        encoding="utf-8",
    )


def main() -> None:
    from dotenv import load_dotenv
    from dynaconf import Dynaconf
    from sqlalchemy import create_engine

    from f1.helpers.logging_setup import configure_logging

    parser = argparse.ArgumentParser(description="Export the website's data.")
    parser.add_argument("--output", type=Path, default=SITE_DATA_PATH)
    args = parser.parse_args()

    configure_logging()
    load_dotenv(SRC_ROOT.parent / ".env")
    settings = Dynaconf(envvar_prefix="DB", load_dotenv=True, dotenv_override=True)
    engine = create_engine(settings.ENGINE_URL)
    try:
        with engine.connect() as conn:
            export_site(conn, args.output)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
