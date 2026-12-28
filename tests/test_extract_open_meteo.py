from datetime import datetime, timezone

import pandas as pd
import pytest

from f1.extract import ExtractOpenMeteo

HOURS = pd.DataFrame(
    {
        "precipitation_probability": [90, 10, 40, 30, 95],
        "precipitation": [5.0, 0.0, 0.4, 0.2, 5.0],
        "temperature_2m": [10.0, 20.0, 22.0, 24.0, 10.0],
        "wind_speed_10m": [50.0, 10.0, 12.0, 14.0, 50.0],
    },
    index=pd.date_range("2027-03-14 15:00", periods=5, freq="h", tz="UTC"),
)


def at(hour, minute=0):
    return datetime(2027, 3, 14, hour, minute, tzinfo=timezone.utc)


def test_a_race_takes_the_hours_it_is_run_in():
    # Rows cover the hour before their time: 15:00-17:00 is in the 16:00 and 17:00 rows
    assert ExtractOpenMeteo._summarize(HOURS, at(15), "race") == {
        "rain_probability": 40,
        "precipitation_mm": 0.4,
        "air_temp": 21.0,
        "wind_kmh": 11.0,
    }


def test_a_session_can_start_within_an_hour():
    forecast = ExtractOpenMeteo._summarize(HOURS, at(16, 30), "qualifying")

    assert forecast["rain_probability"] == 40
    assert forecast["precipitation_mm"] == pytest.approx(0.6)


def test_no_forecast_beyond_the_last_hour():
    assert ExtractOpenMeteo._summarize(HOURS, at(18), "race") is None


def test_an_unknown_chance_of_rain_stays_unknown():
    hours = HOURS.assign(precipitation_probability=None)

    assert (
        ExtractOpenMeteo._summarize(hours, at(15), "race")["rain_probability"] is None
    )
