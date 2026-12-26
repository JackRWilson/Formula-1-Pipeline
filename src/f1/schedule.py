"""Decide whether a race weekend is on, from the FastF1 season schedule."""

import logging
from datetime import datetime, timedelta

import fastf1
import pandas as pd

from f1.helpers.constants import FASTF1_CACHE_PATH

logger = logging.getLogger(__name__)

RACE_FOLLOW_UP = timedelta(hours=36)
SEASON_MONTHS = range(3, 13)


def find_race_weekend(schedule: pd.DataFrame, now: datetime) -> str | None:
    """Name of the event running at `now` (timezone-aware), or None.

    An event runs from its first session's start until RACE_FOLLOW_UP after its
    last session's start.
    """
    now_utc = pd.Timestamp(now).tz_convert("UTC")
    start_columns = [f"Session{number}DateUtc" for number in range(1, 6)]
    for _, event in schedule.iterrows():
        starts = pd.to_datetime(event[start_columns], utc=True).dropna()
        if starts.empty:
            continue
        if starts.min() <= now_utc <= starts.max() + RACE_FOLLOW_UP:
            return str(event["EventName"])
    return None


def current_race_weekend(now: datetime) -> str | None:
    """Look `now` up in this season's schedule, which FastF1 downloads."""
    FASTF1_CACHE_PATH.mkdir(parents=True, exist_ok=True)
    fastf1.Cache.configure(cache_dir=str(FASTF1_CACHE_PATH))
    schedule = fastf1.get_event_schedule(now.year, include_testing=False)
    if schedule.empty:
        if now.month in SEASON_MONTHS:
            raise RuntimeError(f"FastF1 returned no {now.year} schedule")
        logger.info("The %d schedule is not available yet", now.year)
        return None
    return find_race_weekend(schedule, now)
