"""Store predictions for upcoming rounds, or replay past ones to score the model.

    python src/f1/predictions/run.py                        # upcoming rounds
    python src/f1/predictions/run.py --backfill 2026        # store past predictions
    python src/f1/predictions/run.py --evaluate 2024 2025   # score only, store nothing

Replays predict each round from earlier rounds only, as a live run would have.
"""

import argparse
import logging
import sys
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import MetaData, Table, delete, text
from sqlalchemy.engine import Connection

SRC_ROOT = Path(__file__).resolve().parents[2]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from f1.helpers.constants import FASTF1_EVENT_TABLE
from f1.lineup import load_lineup
from f1.predictions.features import KEY, TEAM_LINEAGE, build_features, load_frames
from f1.predictions.model import STAGES, predict_round

logger = logging.getLogger(__name__)


def lineup(
    frames: dict[str, pd.DataFrame],
    season: int,
    round_number: int,
    signed: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Expected drivers of a round without qualifying results.

    Taken from the latest session of the weekend that uses the race drivers (FP1 often
    has stand-ins, so it only counts if nothing else ran), else from the last race.
    Before a season's first race, the drivers `signed` for it replace last year's.
    """

    def of_round(frame: pd.DataFrame, session_type: str) -> pd.DataFrame:
        return frame[
            (frame["season_year"] == season)
            & (frame["round"] == round_number)
            & (frame["session_type"] == session_type)
        ]

    practice, qualifying = frames["practice"], frames["qualifying"]
    races = frames["results"].query("session_type == 'race'").sort_values(KEY)
    last = races[
        (races["season_year"] == races["season_year"].iloc[-1])
        & (races["round"] == races["round"].iloc[-1])
    ]
    if signed is not None and last["season_year"].iloc[0] < season:
        last = _with_signed(last, signed[signed["season_year"] == season])
    for drivers in (
        of_round(practice, "practice_3"),
        of_round(practice, "practice_2"),
        of_round(qualifying, "sprint_qualifying"),
        last,
    ):
        if not drivers.empty:
            return drivers[["driver_id", "team"]].assign(
                season_year=season, round=round_number
            )
    raise ValueError("No earlier race to take a driver lineup from")


def _with_signed(last: pd.DataFrame, signed: pd.DataFrame) -> pd.DataFrame:
    """The signed drivers, and last season's in the seats that are still open."""

    def seat(drivers: pd.DataFrame) -> pd.Series:
        return drivers["team"].replace(TEAM_LINEAGE)

    taken = seat(signed).value_counts()
    left = last[~last["driver_id"].isin(signed["driver_id"].dropna())]
    # A team that signed one of two drivers has one open seat. Nobody knows which of
    # its old drivers keeps it, so take the one listed first: the better finisher
    open_seats = 2 - seat(left).map(taken).fillna(0)
    left = left.sort_values("finish_position")
    left = left[left.groupby(seat(left)).cumcount() < open_seats.loc[left.index]]
    known = signed.dropna(subset=["driver_id"]).astype({"driver_id": "int64"})
    return pd.concat([known, left])[["driver_id", "team"]]


def predict_upcoming(conn: Connection) -> int:
    """Predict every scheduled round without a race result and store it."""
    frames = load_frames(conn)
    events = pd.read_sql(
        text(f"""
            select e.season_year, e.round_number as round, e.event_name
            from {FASTF1_EVENT_TABLE} e
            where e.event_date >= :since
                and not exists (
                    select 1
                    from formula_one.race_result x
                    join formula_one.race r using (race_id)
                    where r.season_year = e.season_year
                        and r.round = e.round_number
                        and x.session_type = 'race'
                )
            order by 1, 2
        """),
        conn,
        params={"since": date.today() - timedelta(days=3)},
    )
    if events.empty:
        logger.info("No upcoming rounds in the schedule; nothing to predict")
        return 0

    qualified = set(
        frames["qualifying"]
        .query("session_type == 'qualifying'")[KEY]
        .itertuples(index=False, name=None)
    )
    signed = load_lineup(conn)
    lineups = [
        lineup(frames, event.season_year, event.round, signed)
        for event in events.itertuples(index=False)
        if (event.season_year, event.round) not in qualified
    ]
    data = build_features(frames, pd.concat(lineups) if lineups else None)

    stored = 0
    for event in events.itertuples(index=False):
        entries = _round(data, event.season_year, event.round)
        if (event.season_year, event.round) in qualified:
            stage = "post_qualifying"
        elif entries["has_practice"].any():
            stage = "post_practice"
        else:
            stage = "pre_weekend"
        predictions = predict_round(data[data["race_rank"].notna()], entries, stage)
        stored += store(conn, predictions, is_backtest=False)
        logger.info("Predicted %s %s (%s)", event.season_year, event.event_name, stage)
    conn.commit()
    return stored


def replay(conn: Connection, seasons: list[int]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Predictions for all stages of past rounds, and the features behind them."""
    data = build_features(load_frames(conn))
    rounds = data.loc[data["season_year"].isin(seasons), KEY].drop_duplicates()
    if rounds.empty:
        raise ValueError(f"No races stored for {seasons}")
    predictions = []
    for season, round_number in rounds.itertuples(index=False):
        earlier = (data["season_year"] < season) | (
            (data["season_year"] == season) & (data["round"] < round_number)
        )
        entries = _round(data, season, round_number)
        predictions += [predict_round(data[earlier], entries, s) for s in STAGES]
    logger.info("Replayed %d rounds of %s", len(rounds), seasons)
    return pd.concat(predictions, ignore_index=True), data


def evaluate(predictions: pd.DataFrame, data: pd.DataFrame) -> pd.DataFrame:
    """Score predictions, next to what simple rules would have predicted."""
    row_key = [*KEY, "driver_id"]
    actual = {"qualifying": "qualifying_position", "race": "race_order"}
    rules = [
        ("qualifying", "rule: season average", "driver_season_quali"),
        ("qualifying", "rule: practice order", "practice_gap"),
        ("race", "rule: season average", "driver_season_race"),
        ("race", "rule: qualifying order", "quali_grid"),
        ("race", "rule: starting grid", "grid"),
    ]
    rounds = predictions[KEY].drop_duplicates()
    scored = data.merge(rounds, on=KEY)
    cases = [
        (session, stage, group.merge(data[[*row_key, *actual.values()]], on=row_key))
        for (session, stage), group in predictions.groupby(["session_type", "stage"])
    ]
    cases = [(s, n, g, "predicted_position") for s, n, g in cases]
    cases += [(session, name, scored, column) for session, name, column in rules]

    rows = []
    for session, name, group, column in cases:
        group = group.dropna(subset=[actual[session]])
        by_round = [group[key] for key in KEY]
        truth = group[actual[session]].astype(float).groupby(by_round).rank("first")
        guess = group[column].astype(float).groupby(by_round).rank("first")
        count = group.groupby(KEY).ngroups
        rows.append(
            {
                "session": session,
                "prediction": name,
                "rounds": count,
                "avg_places_off": (truth - guess).abs().mean(),
                "winner_right": ((truth == 1) & (guess == 1)).sum() / count,
                "podium_right": ((truth <= 3) & (guess <= 3)).sum() / count / 3,
                "top10_right": ((truth <= 10) & (guess <= 10)).sum() / count / 10,
            }
        )
    return pd.DataFrame(rows).sort_values(["session", "avg_places_off"]).round(3)


def store(conn: Connection, predictions: pd.DataFrame, is_backtest: bool) -> int:
    """Replace the stored predictions of these rounds and stages."""
    table = Table("prediction", MetaData(), schema="formula_one", autoload_with=conn)
    teams = dict(
        conn.execute(
            text("select constructor_name, constructor_id from formula_one.constructor")
        ).all()
    )
    rows = predictions.assign(
        constructor_id=predictions["team"].map(teams), is_backtest=is_backtest
    ).drop(columns="team")
    for season, round_number, stage in (
        rows[[*KEY, "stage"]].drop_duplicates().itertuples(index=False)
    ):
        conn.execute(
            delete(table).where(
                table.c.season_year == int(season),
                table.c.round == int(round_number),
                table.c.stage == stage,
            )
        )
    records = rows.astype(object).where(rows.notna(), None).to_dict("records")
    conn.execute(table.insert(), records)
    return len(records)


def _round(data: pd.DataFrame, season: int, round_number: int) -> pd.DataFrame:
    return data[(data["season_year"] == season) & (data["round"] == round_number)]


def main() -> None:
    from dotenv import load_dotenv
    from dynaconf import Dynaconf
    from sqlalchemy import create_engine

    from f1.helpers.logging_setup import configure_logging
    from f1.migrate import upgrade_to_head

    parser = argparse.ArgumentParser(description="Predict F1 qualifying and races.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--backfill", type=int, nargs="+", metavar="SEASON")
    mode.add_argument("--evaluate", type=int, nargs="+", metavar="SEASON")
    args = parser.parse_args()

    configure_logging()
    load_dotenv(SRC_ROOT.parent / ".env")
    settings = Dynaconf(envvar_prefix="DB", load_dotenv=True, dotenv_override=True)
    engine = create_engine(settings.ENGINE_URL)
    try:
        if not args.evaluate:
            upgrade_to_head(engine)
        with engine.connect() as conn:
            if not (args.backfill or args.evaluate):
                logger.info("Stored %d predictions", predict_upcoming(conn))
                return
            predictions, data = replay(conn, args.backfill or args.evaluate)
            scores = evaluate(predictions, data).to_string(index=False)
            logger.info("Scores:\n%s", scores)
            if args.backfill:
                stored = store(conn, predictions, is_backtest=True)
                conn.commit()
                logger.info("Stored %d backtest predictions", stored)
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
