"""Build the retention dataset: one row per driver and season, with what they did next."""

import logging
from pathlib import Path

import pandas as pd
from sqlalchemy import text
from sqlalchemy.engine import Connection

from f1.predictions.features import TEAM_LINEAGE

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[3]
QUERY_PATH = PROJECT_ROOT / "sql" / "retention_dataset.sql"
CONTRACTS_PATH = PROJECT_ROOT / "data" / "reference" / "driver_contracts.csv"

# Drivers with fewer races in a season were stand-ins, without a seat of their own
MIN_RACES = 5

SEASON = ["year", "driver_id"]


def load_retention_dataset(conn: Connection) -> pd.DataFrame:
    query = QUERY_PATH.read_text(encoding="utf-8")
    return build_retention_dataset(pd.read_sql_query(text(query), conn))


def build_retention_dataset(results: pd.DataFrame) -> pd.DataFrame:
    """Aggregate race results by season. Sprints only count towards points.

    `outcome` is stayed, switched or left (no seat the next season), and `retained`
    is whether the driver stayed. Both are empty for the latest season.
    """
    results = results.sort_values(["year", "round"])
    results["seat"] = results["team"].replace(TEAM_LINEAGE)
    races = results[results["session_type"] == "race"].copy()
    races["grid_win"] = _beat_teammate(races, "starting_position")
    races["race_win"] = _beat_teammate(races, "finish_position")

    data = races.groupby(SEASON).agg(
        first=("first", "last"),
        last=("last", "last"),
        date_of_birth=("date_of_birth", "last"),
        team=("team", "last"),
        seat=("seat", "last"),
        races=("round", "size"),
        best_finish=("finish_position", "min"),
        grid_vs_teammate=("grid_win", "mean"),
        race_vs_teammate=("race_win", "mean"),
    )
    data["points"] = results.groupby(SEASON)["points"].sum()
    data = data.reset_index()

    data["season_rank"] = _rank(data, ["points", "best_finish"], [False, True])
    team_points = results.groupby(["year", "seat"], as_index=False)["points"].sum()
    team_points["team_rank"] = _rank(team_points, ["points"], [False])
    data = data.merge(team_points[["year", "seat", "team_rank"]], on=["year", "seat"])

    season_end = pd.to_datetime(data["year"].astype(str) + "-12-31")
    born = pd.to_datetime(data["date_of_birth"])
    data["age"] = (season_end - born).dt.days / 365.25

    data = _add_outcome(data, races)
    data = data[data["races"] >= MIN_RACES].drop(columns="date_of_birth")
    return data.sort_values(["year", "season_rank"], ignore_index=True)


def add_contracts(data: pd.DataFrame, path: Path = CONTRACTS_PATH) -> pd.DataFrame:
    """Add when each driver's contract ended or ends, from a list kept by hand.

    Only shown on the website: too few seasons are known for the model to learn from.
    """
    contracts = pd.read_csv(path, keep_default_na=False).rename(
        columns={"season_year": "year", "first_name": "first", "last_name": "last"}
    )
    contracts["confirmed"] = contracts["confirmed"].eq("yes")
    names = ["year", "first", "last"]
    unknown = contracts.merge(data[names], on=names, how="left", indicator=True)
    unknown = unknown.loc[unknown["_merge"] == "left_only", "last"]
    if not unknown.empty:
        logger.warning("Contracts of unknown drivers: %s", ", ".join(unknown))
    return data.merge(
        contracts.rename(
            columns={
                "confirmed": "contract_confirmed",
                "note": "contract_note",
                "source": "contract_source",
            }
        ),
        on=names,
        how="left",
        validate="one_to_one",
    )


def add_lineup(data: pd.DataFrame, lineup: pd.DataFrame) -> pd.DataFrame:
    """Add what is announced about the seats of the latest season's drivers.

    `signed` is stayed, switched, or left once both of a team's seats have gone to
    others, and empty while a driver may still sign. Unlike `outcome` it can change,
    so the model isn't scored on it.
    """
    latest = data["year"].max()
    lineup = lineup[lineup["season_year"] == latest + 1]
    teams = lineup.dropna(subset=["driver_id"]).set_index("driver_id")["team"]
    seats = lineup["team"].replace(TEAM_LINEAGE).value_counts()

    current = data["year"] == latest
    team = data["driver_id"].map(teams).where(current)
    full = current & data["seat"].map(seats).ge(2)
    signed = pd.Series(None, index=data.index, dtype=object)
    signed[full] = "left"
    signed[team.notna()] = "switched"
    signed[team.replace(TEAM_LINEAGE) == data["seat"]] = "stayed"
    return data.assign(signed=signed, signed_team=team)


def newcomers(data: pd.DataFrame, lineup: pd.DataFrame) -> list[dict]:
    """Drivers signed for the next season who had no full-time seat in the latest one."""
    latest = data["year"].max()
    had_seat = data.loc[data["year"] == latest, "driver_id"]
    lineup = lineup[lineup["season_year"] == latest + 1]
    new = lineup[~lineup["driver_id"].isin(had_seat)]
    return new.rename(columns={"driver_name": "name"})[["name", "team"]].to_dict(
        "records"
    )


def _beat_teammate(races: pd.DataFrame, position: str) -> pd.Series:
    """1 if ahead of the teammate, 0 if behind, empty if neither has a position."""
    order = races[position].astype(float).fillna(99)
    teammates = order.groupby([races["year"], races["round"], races["seat"]])
    other = teammates.transform("sum") - order
    beat = (order < other).astype(float)
    return beat.where((teammates.transform("size") == 2) & (order != other))


def _rank(data: pd.DataFrame, columns: list[str], ascending: list[bool]) -> pd.Series:
    order = data.sort_values(columns, ascending=ascending)
    return order.groupby("year").cumcount() + 1


def _add_outcome(data: pd.DataFrame, races: pd.DataFrame) -> pd.DataFrame:
    following = data.loc[data["races"] >= MIN_RACES, SEASON].merge(
        races.groupby(SEASON, as_index=False)[["seat", "team"]].first()
    )
    following["year"] -= 1
    data = data.merge(
        following.rename(columns={"seat": "next_seat", "team": "next_team"}),
        on=SEASON,
        how="left",
    )
    data["outcome"] = "switched"
    data.loc[data["next_seat"] == data["seat"], "outcome"] = "stayed"
    data.loc[data["next_seat"].isna(), "outcome"] = "left"
    latest = data["year"] == races["year"].max()
    data["outcome"] = data["outcome"].mask(latest)
    data["retained"] = (data["outcome"] == "stayed").astype(float).mask(latest)
    return data
