"""How many flags, safety cars and first-lap retirements to expect at each race.

Only yellow flags depend on the circuit. On 2020-2026, a circuit's own history made
the chances of red flags, safety cars and first-lap retirements worse, so those are
averages over recent races.
"""

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

from f1.helpers.constants import FASTF1_SESSION_TABLE

HALFLIFE = 40  # races
CIRCUIT_WEIGHT = 4  # the average counts as this many sessions at the circuit
MIN_SESSIONS = 10  # earlier sessions needed to expect anything
SESSION_ORDER = [
    "practice_1",
    "practice_2",
    "practice_3",
    "sprint_qualifying",
    "sprint",
    "qualifying",
    "race",
]
USUAL_SESSIONS = ["practice_1", "practice_2", "practice_3", "qualifying", "race"]


def load_incidents(conn: Connection) -> tuple[pd.DataFrame, pd.DataFrame]:
    """What happened in each session so far, and the sessions of every round."""
    incidents = pd.read_sql(
        text("""
            select r.season_year as season, r.round, c.circuit_name as circuit,
                x.session_type as session,
                x.yellow_flag_count + x.double_yellow_flag_count as yellow,
                (x.red_flag_count > 0)::int as red,
                (x.safety_car_count > 0)::int as safety_car,
                (x.vsc_count > 0)::int as virtual_safety_car,
                (
                    select max((d.result_status = 'NC' and d.laps_completed = 0)::int)
                    from formula_one.race_result d
                    where d.race_id = x.race_id and d.session_type = x.session_type
                ) as first_lap
            from formula_one.race_control_summary x
            join formula_one.race r using (race_id)
            left join formula_one.circuit c using (circuit_id)
            order by season, round
        """),
        conn,
    )
    schedule = pd.read_sql(
        text(f"""
            select season_year as season, round_number as round,
                replace(replace(lower(session_name), ' ', '_'),
                    'sprint_shootout', 'sprint_qualifying') as session
            from {FASTF1_SESSION_TABLE}
        """),
        conn,
    )
    return incidents, schedule


def add_expectations(
    seasons: dict[int, list[dict]], incidents: pd.DataFrame, schedule: pd.DataFrame
) -> None:
    """Give each race an `expected` entry, using only earlier rounds."""
    planned = schedule.groupby(["season", "round"])["session"].agg(set).to_dict()
    for season, races in seasons.items():
        for race in races:
            key = (season, race["round"])
            earlier = incidents[
                (incidents["season"] < season)
                | ((incidents["season"] == season) & (incidents["round"] < key[1]))
            ]
            sessions = planned.get(key) or USUAL_SESSIONS
            race["expected"] = expect(earlier, race["circuit"], sessions)


def expect(earlier: pd.DataFrame, circuit: str | None, sessions) -> dict | None:
    flags, chances = [], None
    for session in SESSION_ORDER:
        past = earlier[earlier["session"] == session]
        if session not in sessions or len(past) < MIN_SESSIONS:
            continue
        usual = past[["yellow", "red"]].ewm(halflife=HALFLIFE).mean().iloc[-1]
        here = past.loc[past["circuit"] == circuit, "yellow"]
        yellow = (here.sum() + CIRCUIT_WEIGHT * usual["yellow"]) / (
            len(here) + CIRCUIT_WEIGHT
        )
        flags.append(
            {
                "session": session,
                "yellow": round(float(yellow), 1),
                "red": round(float(usual["red"]), 3),
            }
        )
        if session == "race":
            columns = ["safety_car", "virtual_safety_car", "first_lap"]
            recent = past[columns].astype(float).ewm(halflife=HALFLIFE).mean().iloc[-1]
            chances = {name: round(float(recent[name]), 3) for name in columns}
    return {"sessions": flags, "race": chances} if flags else None
