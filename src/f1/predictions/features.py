"""Driver features for predicting qualifying and race order.

Every row is one driver at one round. A feature only uses what is known before the
session it predicts: form columns come from earlier rounds, and same-weekend columns
come from sessions that run first. Upcoming rounds are added as rows without results,
so training and scoring go through exactly the same code.
"""

import numpy as np
import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

KEY = ["season_year", "round"]
FORM_HALFLIFE = 5  # rounds

# Renamed teams keep their form
TEAM_LINEAGE = {
    "Force India": "Aston Martin",
    "Racing Point": "Aston Martin",
    "Toro Rosso": "Racing Bulls",
    "AlphaTauri": "Racing Bulls",
    "Renault": "Alpine",
    "Sauber": "Audi",
    "Alfa Romeo": "Audi",
    "Kick Sauber": "Audi",
}

FORM = [
    "driver_quali_form",
    "driver_gap_form",
    "driver_race_form",
    "driver_season_quali",
    "driver_season_race",
    "team_quali_form",
    "team_gap_form",
    "team_race_form",
    "team_season_quali",
]
PRACTICE = ["practice_gap", "practice_rank", "sprint_quali_rank"]
RACE_PRACTICE = ["long_run_gap", "sprint_rank"]
RACE_PACE = ["qualifying_pace", "driver_pace_form", "team_pace_form"]
FRONT_RUNNER = ["driver_win_form", "driver_podium_form", "team_win_form"]


def load_frames(conn: Connection) -> dict[str, pd.DataFrame]:
    """Read the raw session tables, keyed by season and round."""

    def read(sql: str) -> pd.DataFrame:
        return pd.read_sql(text(sql), conn)

    return {
        "results": read("""
            select r.season_year, r.round, x.driver_id, c.constructor_name as team,
                x.session_type, x.finish_position, x.result_status,
                x.laps_completed
            from formula_one.race_result x
            join formula_one.race r using (race_id)
            left join formula_one.constructor c using (constructor_id)
        """),
        "qualifying": read("""
            select r.season_year, r.round, x.driver_id, c.constructor_name as team,
                x.session_type, x.q1_seconds, x.q2_seconds, x.q3_seconds,
                x.qualifying_position
            from formula_one.qualifying_result x
            join formula_one.race r using (race_id)
            left join formula_one.constructor c using (constructor_id)
        """),
        "grids": read("""
            select r.season_year, r.round, x.driver_id,
                x.starting_position as grid_position
            from formula_one.starting_grid x
            join formula_one.race r using (race_id)
            where x.session_type = 'race'
        """),
        "practice": read("""
            select r.season_year, r.round, x.driver_id, c.constructor_name as team,
                x.session_type, x.best_lap_seconds
            from formula_one.practice_result x
            join formula_one.race r using (race_id)
            left join formula_one.constructor c using (constructor_id)
        """),
        "stints": read("""
            select r.season_year, r.round, x.driver_id, x.session_type,
                x.tire_compound, x.lap_count, x.avg_pace_seconds
            from formula_one.driver_session_tire_performance x
            join formula_one.race r using (race_id)
            where x.session_type like 'practice%' or x.session_type = 'race'
        """),
    }


def _rank_share(values: pd.Series, keys: list[pd.Series]) -> pd.Series:
    """Rank within a round, scaled to 0 (first) .. 1 (last)."""
    groups = values.groupby(keys)
    return (groups.rank() - 1) / (groups.transform("count") - 1).clip(lower=1)


def race_order(results: pd.DataFrame) -> pd.Series:
    """Finishing order with retirements placed last, by distance covered."""
    position = results["finish_position"].astype(float)
    laps = results["laps_completed"].astype(float).fillna(0)
    return position.fillna(1000 - laps)


def build_features(
    frames: dict[str, pd.DataFrame], upcoming: pd.DataFrame | None = None
) -> pd.DataFrame:
    """One row per driver and round. `upcoming` has season_year, round, driver_id, team."""
    results, qualifying = frames["results"], frames["qualifying"]
    race = results[results["session_type"] == "race"].drop(columns="session_type")
    quali = qualifying[qualifying["session_type"] == "qualifying"].drop(
        columns="session_type"
    )
    row_key = [*KEY, "driver_id"]
    entries = [quali[[*row_key, "team"]], race[[*row_key, "team"]]]
    if upcoming is not None:
        entries.append(upcoming[[*row_key, "team"]])
    data = (
        pd.concat(entries).drop_duplicates(row_key).sort_values(row_key, kind="stable")
    )
    data["lineage"] = data["team"].replace(TEAM_LINEAGE)
    data = data.merge(quali.drop(columns="team"), on=row_key, how="left")
    data = data.merge(race.drop(columns="team"), on=row_key, how="left")
    data = data.merge(frames["grids"], on=row_key, how="left")
    keys = [data[key] for key in KEY]

    # Targets
    data["quali_rank"] = _rank_share(data["qualifying_position"].astype(float), keys)
    data["race_order"] = race_order(data).where(data["result_status"].notna())
    data["race_rank"] = _rank_share(data["race_order"], keys)
    data["dnf"] = data["result_status"].eq("NC").astype(float)
    data.loc[data["result_status"].isna(), "dnf"] = np.nan
    # Pace among finishers only, so one retirement does not look like a slow car
    data["finish_rank"] = _rank_share(data["finish_position"].astype(float), keys)
    data["quali_gap"] = _qualifying_gap(data, keys)
    # Best lap of all segments, which is known before the race: how fast, not just where
    lap = data[["q1_seconds", "q2_seconds", "q3_seconds"]].astype(float).min(axis=1)
    gap = 100 * (lap / lap.groupby(keys).transform("min") - 1)
    data["qualifying_pace"] = gap.clip(upper=3).fillna(3)
    raced = data["race_order"].notna()
    data["won"] = data["race_order"].eq(1).astype(float).where(raced)
    data["podium"] = data["race_order"].le(3).astype(float).where(raced)
    data = data.merge(_race_pace(frames["stints"]), on=row_key, how="left")

    data = _add_form(data)
    data = _add_weekend(data, frames)

    # Use the official grid, which includes penalties, and qualifying order until its published
    # Drivers missing from either start last or from the pit lane
    size = data.groupby(KEY)["driver_id"].transform("count")
    qualified = data["qualifying_position"].astype(float).fillna(size).clip(upper=size)
    official = data["grid_position"].astype(float)
    data["has_grid"] = official.notna().groupby(keys).transform("any")
    official = official.fillna(size).clip(upper=size).where(data["has_grid"], qualified)
    data["quali_grid"] = (qualified - 1) / (size - 1)
    data["grid"] = (official - 1) / (size - 1)
    return data


def _qualifying_gap(data: pd.DataFrame, keys: list[pd.Series]) -> pd.Series:
    """Percent off the best time of the last segment the driver took part in."""
    gap = pd.Series(np.nan, index=data.index)
    for column in ("q1_seconds", "q2_seconds", "q3_seconds"):
        times = data[column].astype(float)
        segment = 100 * (times / times.groupby(keys).transform("min") - 1)
        gap = segment.where(segment.notna(), gap)
    return gap.clip(upper=5)


def _race_pace(stints: pd.DataFrame) -> pd.DataFrame:
    """Percent off the median race pace on the same tires, averaged over the laps."""
    race = stints[(stints["session_type"] == "race") & (stints["lap_count"] >= 5)]
    pace = race["avg_pace_seconds"].astype(float)
    median = pace.groupby([race[key] for key in [*KEY, "tire_compound"]])
    gap = (100 * (pace / median.transform("median") - 1)).clip(-3, 3)
    totals = (
        race.assign(weighted=gap * race["lap_count"])
        .groupby([*KEY, "driver_id"])[["weighted", "lap_count"]]
        .sum()
    )
    pace = totals["weighted"] / totals["lap_count"]
    return pace.rename("race_pace").reset_index()


def _add_form(data: pd.DataFrame) -> pd.DataFrame:
    """Averages over earlier rounds. shift() keeps the current round out."""

    def recent(values: pd.Series, halflife: float = FORM_HALFLIFE) -> pd.Series:
        return values.shift().ewm(halflife=halflife, ignore_na=True).mean()

    def so_far(values: pd.Series) -> pd.Series:
        return values.shift().expanding().mean()

    driver = data.groupby("driver_id")
    season = data.groupby(["driver_id", "season_year"])
    data["driver_quali_form"] = driver["quali_rank"].transform(recent)
    data["driver_gap_form"] = driver["quali_gap"].transform(recent)
    data["driver_race_form"] = driver["finish_rank"].transform(recent)
    data["driver_season_quali"] = season["quali_rank"].transform(so_far)
    data["driver_season_race"] = season["finish_rank"].transform(so_far)
    data["driver_dnf_form"] = driver["dnf"].transform(recent)
    data["driver_pace_form"] = driver["race_pace"].transform(recent)
    data["driver_win_form"] = driver["won"].transform(recent, halflife=8)
    data["driver_podium_form"] = driver["podium"].transform(recent, halflife=6)

    team_results = ["quali_rank", "quali_gap", "finish_rank", "dnf", "race_pace", "won"]
    team = (
        data.groupby(["lineage", *KEY])[team_results]
        .mean()
        .reset_index()
        .sort_values(["lineage", *KEY])
    )
    by_team = team.groupby("lineage")
    team["team_quali_form"] = by_team["quali_rank"].transform(recent)
    team["team_gap_form"] = by_team["quali_gap"].transform(recent)
    team["team_race_form"] = by_team["finish_rank"].transform(recent)
    team["team_dnf_form"] = by_team["dnf"].transform(recent)
    team["team_pace_form"] = by_team["race_pace"].transform(recent)
    team["team_win_form"] = by_team["won"].transform(recent, halflife=6)
    team["team_season_quali"] = team.groupby(["lineage", "season_year"])[
        "quali_rank"
    ].transform(so_far)
    team = team.drop(columns=team_results)
    data = data.merge(team, on=["lineage", *KEY], how="left")

    # New drivers start from their team's form, new teams from the back of the grid
    # Early in a season, longer-term form stands in for the season average.
    for fill, source in (
        ("team_quali_form", 0.85),
        ("team_gap_form", 2.5),
        ("team_race_form", 0.85),
        ("team_season_quali", "team_quali_form"),
        ("driver_quali_form", "team_quali_form"),
        ("driver_gap_form", "team_gap_form"),
        ("driver_race_form", "team_race_form"),
        ("driver_season_quali", "driver_quali_form"),
        ("driver_season_race", "driver_race_form"),
        ("team_dnf_form", 0.12),
        ("driver_dnf_form", "team_dnf_form"),
        ("team_pace_form", 0.4),
        ("driver_pace_form", "team_pace_form"),
        ("team_win_form", 0.0),
        ("driver_win_form", 0.0),
        ("driver_podium_form", 0.0),
    ):
        data[fill] = data[fill].fillna(
            data[source] if isinstance(source, str) else source
        )
    return data


def _add_weekend(data: pd.DataFrame, frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Same-weekend sessions that run before qualifying or the race."""
    row_key = [*KEY, "driver_id"]
    practice = frames["practice"].copy()
    lap = practice["best_lap_seconds"].astype(float)
    session = [practice[key] for key in [*KEY, "session_type"]]
    practice["practice_gap"] = (
        100 * (lap / lap.groupby(session).transform("min") - 1)
    ).clip(upper=5)
    # A driver's best session, so a missed or disrupted one does not count against them.
    best = practice.groupby(row_key)["practice_gap"].min().reset_index()
    data = data.merge(best, on=row_key, how="left")

    stints = frames["stints"]
    stints = stints[
        (stints["lap_count"] >= 5) & (stints["session_type"] != "race")
    ].copy()
    pace = stints["avg_pace_seconds"].astype(float)
    group = [stints[key] for key in [*KEY, "session_type", "tire_compound"]]
    stints["long_run_gap"] = (
        100 * (pace / pace.groupby(group).transform("median") - 1)
    ).clip(-3, 3)
    long_run = stints.groupby(row_key)["long_run_gap"].mean().reset_index()
    data = data.merge(long_run, on=row_key, how="left")

    sprint_quali = frames["qualifying"].query("session_type == 'sprint_qualifying'")
    sprint_quali = sprint_quali[[*row_key, "qualifying_position"]].rename(
        columns={"qualifying_position": "sprint_quali_rank"}
    )
    sprint = frames["results"].query("session_type == 'sprint'").copy()
    sprint["sprint_rank"] = race_order(sprint)
    data = data.merge(sprint_quali, on=row_key, how="left")
    data = data.merge(sprint[[*row_key, "sprint_rank"]], on=row_key, how="left")

    keys = [data[key] for key in KEY]
    data["has_practice"] = data["practice_gap"].notna().groupby(keys).transform("any")
    data["practice_rank"] = _rank_share(data["practice_gap"], keys)
    for column in ("sprint_quali_rank", "sprint_rank"):
        data[column] = _rank_share(data[column].astype(float), keys)

    data["practice_gap"] = data["practice_gap"].fillna(data["driver_gap_form"])
    data["long_run_gap"] = data["long_run_gap"].fillna(0)
    data["practice_rank"] = data["practice_rank"].fillna(data["driver_quali_form"])
    data["sprint_quali_rank"] = data["sprint_quali_rank"].fillna(data["practice_rank"])
    data["sprint_rank"] = data["sprint_rank"].fillna(data["driver_race_form"])
    return data
