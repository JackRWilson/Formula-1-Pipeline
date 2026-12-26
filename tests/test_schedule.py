import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import pandas as pd

from f1 import schedule


def utc(*parts):
    return datetime(*parts, tzinfo=timezone.utc)


SEASON = pd.DataFrame(
    {
        "EventName": ["Italian Grand Prix"],
        "Session1DateUtc": [pd.Timestamp("2026-09-04 10:30")],
        "Session2DateUtc": [pd.Timestamp("2026-09-04 14:00")],
        "Session3DateUtc": [pd.Timestamp("2026-09-05 10:30")],
        "Session4DateUtc": [pd.NaT],
        "Session5DateUtc": [pd.Timestamp("2026-09-06 13:00")],
    }
)


class RaceWeekendTests(unittest.TestCase):
    def test_window_runs_from_first_session_to_36h_after_race_start(self):
        cases = {
            utc(2026, 9, 4, 0): None,
            utc(2026, 9, 4, 12): "Italian Grand Prix",
            utc(2026, 9, 8, 0): "Italian Grand Prix",
            utc(2026, 9, 8, 12): None,
        }
        for now, expected in cases.items():
            with self.subTest(now=now):
                self.assertEqual(schedule.find_race_weekend(SEASON, now), expected)

    def test_empty_schedule_is_an_error_only_during_the_season(self):
        with (
            patch.object(schedule.fastf1.Cache, "configure"),
            patch.object(
                schedule.fastf1, "get_event_schedule", return_value=SEASON.iloc[:0]
            ),
        ):
            self.assertIsNone(schedule.current_race_weekend(utc(2027, 1, 5)))
            with self.assertRaises(RuntimeError):
                schedule.current_race_weekend(utc(2027, 6, 5))


if __name__ == "__main__":
    unittest.main()
