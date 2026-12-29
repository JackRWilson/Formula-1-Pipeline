"""Build pipeline.json: what the website's Pipeline page shows.

The page is public, so it names a failed step but never includes its error text.
"""

from collections.abc import Iterable

from sqlalchemy import text
from sqlalchemy.engine import Connection

from f1.helpers.constants import (
    F1SITE_MANIFEST_TABLE,
    FASTF1_EVENT_TABLE,
    FASTF1_SESSION_TABLE,
)
from f1.schedule import RACE_FOLLOW_UP

RUN_HOURS_UTC = tuple(
    range(0, 24, 3)
)  # keep in step with the schedule in dags/f1_etl.py
RECENT_RUNS = 10

STEPS = """
    select run_id, run_type, step, status, started_at, finished_at
    from formula_one.pipeline_step
    where run_id in (
        select run_id from formula_one.pipeline_step
        group by run_id having bool_and(
            step in (
                'migrate', 'is_race_weekend', 'extract_forecast', 'update_lineup'
            )
        ) = :only_check
        order by min(started_at) desc limit :runs
    )
    order by started_at
"""
LAST_LOAD = """
    select max(finished_at) from formula_one.pipeline_step
    where step = 'transform_and_load' and status = 'success'
"""
WINDOWS = f"""
    select season, round, confirmed, first_session as start,
        last_session + :follow_up as end
    from (
        select e.season_year as season, e.round_number as round,
            count(s.session_start_utc) > 0 as confirmed,
            coalesce(min(s.session_start_utc), e.event_date - interval '2 days')
                as first_session,
            coalesce(max(s.session_start_utc), e.event_date + interval '14 hours')
                as last_session
        from {FASTF1_EVENT_TABLE} e
        left join {FASTF1_SESSION_TABLE} s using (season_year, round_number)
        group by e.season_year, e.round_number, e.event_date
    ) events
    where last_session + :follow_up > now()
    order by start
"""
SOURCES = f"""
    select 'Formula 1 website' as name, 'pages' as unit, status, count(*) as total,
        max(scraped_at) as last_read
    from {F1SITE_MANIFEST_TABLE} group by status
    union all
    select 'FastF1', 'sessions', status, count(*), max(scraped_at)
    from {FASTF1_SESSION_TABLE} group by status
"""
STORED = """
    select
        (select count(distinct race_id) from formula_one.race_result) as "Races",
        (select count(*) from formula_one.driver) as "Drivers",
        (select count(*) from formula_one.circuit) as "Circuits",
        (select count(*) from formula_one.race_result) as "Race results",
        (select count(*) from formula_one.qualifying_result) as "Qualifying results",
        (select count(*) from formula_one.practice_result) as "Practice results",
        (select count(*) from formula_one.pit_stop) as "Pit stops",
        (select count(*) from formula_one.prediction) as "Predictions"
"""
LATEST_RACE = """
    select season_year as season, round from formula_one.race
    where exists (
        select from formula_one.race_result
        where race_id = race.race_id and session_type = 'race'
    )
    order by race_date desc limit 1
"""
LAST_PREDICTION = """
    select max(created_at) from formula_one.prediction where not is_backtest
"""


def build_pipeline_page(conn: Connection, races: list[dict]) -> dict:
    """`races` is the exported schedule, so events have the same names everywhere."""

    def read(query: str, **values: object) -> list[dict]:
        return [dict(row) for row in conn.execute(text(query), values).mappings()]

    names = {(race["season"], race["round"]): race["name"] for race in races}
    windows = read(WINDOWS, follow_up=RACE_FOLLOW_UP)
    latest = read(LATEST_RACE)
    checks = group_runs(read(STEPS, runs=1, only_check=True))
    for row in windows + latest:
        row["name"] = names.get((row["season"], row["round"]))
    return {
        "run_hours_utc": RUN_HOURS_UTC,
        "runs": group_runs(read(STEPS, runs=RECENT_RUNS, only_check=False)),
        "last_check": checks[0] if checks else None,
        "last_load": conn.execute(text(LAST_LOAD)).scalar(),
        "last_prediction": conn.execute(text(LAST_PREDICTION)).scalar(),
        "latest_race": latest[0] if latest else None,
        "windows": windows,
        "sources": group_sources(read(SOURCES)),
        "stored": read(STORED)[0],
    }


def group_runs(steps: Iterable[dict]) -> list[dict]:
    """Runs with their steps, newest first."""
    runs: dict[str, dict] = {}
    for row in steps:
        row = dict(row)
        run_id, run_type = row.pop("run_id"), row.pop("run_type")
        prefix, _, due = run_id.partition("scheduled__")
        due_at = due if due and not prefix else None
        run = runs.setdefault(run_id, {"type": run_type, "due_at": due_at, "steps": []})
        run["steps"].append(row)
    for run in runs.values():
        statuses = {step["status"] for step in run["steps"]}
        run["status"] = next(
            (status for status in ("failed", "running") if status in statuses),
            "success",
        )
        run["started_at"] = min(step["started_at"] for step in run["steps"])
        run["finished_at"] = max(
            (step["finished_at"] for step in run["steps"] if step["finished_at"]),
            default=None,
        )
    return sorted(runs.values(), key=lambda run: run["started_at"], reverse=True)


def group_sources(rows: Iterable[dict]) -> list[dict]:
    sources: dict[str, dict] = {}
    for row in rows:
        source = sources.setdefault(
            row["name"],
            {"name": row["name"], "unit": row["unit"], "last_read": None, "counts": {}},
        )
        source["counts"][row["status"]] = row["total"]
        source["last_read"] = max(
            filter(None, (source["last_read"], row["last_read"])), default=None
        )
    return list(sources.values())
