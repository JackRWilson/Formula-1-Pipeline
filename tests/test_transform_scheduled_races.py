import unittest

import pandas as pd

from f1.transform import TransformRace


class ScheduledRaceTests(unittest.TestCase):
    def test_schedule_adds_missing_race_and_keeps_completed_race_id(self):
        races = pd.DataFrame(
            {
                "race_id": ["Singapore_2026"],
                "season_year": [2026],
                "round": [17],
                "circuit_name": ["Marina Bay Street Circuit"],
                "city": ["Singapore"],
                "race_name": ["Singapore"],
                "race_date": [pd.Timestamp("2026-10-11")],
                "source_url": ["https://example.test/singapore"],
            }
        )
        schedule = pd.DataFrame(
            {
                "season_year": [2026, 2026],
                "round_number": [17, 23],
                "event_name": ["Singapore", "Las Vegas Grand Prix"],
                "country": ["Singapore", "United States"],
                "location": ["Singapore", "Las Vegas"],
                "event_date": [
                    pd.Timestamp("2026-10-11"),
                    pd.Timestamp("2026-11-21"),
                ],
            }
        )
        event_circuits = pd.DataFrame(
            {
                "season_year": [2026],
                "round_number": [23],
                "circuit_name": ["Las Vegas Strip Circuit"],
            }
        )

        result = TransformRace._append_scheduled_races(
            races, schedule, event_circuits
        )

        self.assertEqual(len(result), 2)
        scheduled = result.loc[result["round"] == 23].iloc[0]
        self.assertEqual(scheduled["race_id"], "Las Vegas Grand Prix_2026")
        self.assertEqual(scheduled["race_name"], "Las Vegas Grand Prix")
        self.assertEqual(scheduled["circuit_name"], "Las Vegas Strip Circuit")
        self.assertEqual(
            result.loc[result["round"] == 17, "race_id"].iloc[0], "Singapore_2026"
        )

    def test_schedule_rejects_duplicate_season_round_keys(self):
        schedule = pd.DataFrame(
            {
                "season_year": [2026, 2026],
                "round_number": [23, 23],
                "event_name": ["Event A", "Event B"],
                "country": ["Country", "Country"],
                "location": ["City", "City"],
                "event_date": [pd.Timestamp("2026-11-21")] * 2,
            }
        )

        with self.assertRaisesRegex(ValueError, "duplicate season/round"):
            TransformRace._append_scheduled_races(
                pd.DataFrame(),
                schedule,
                pd.DataFrame(columns=["season_year", "round_number", "circuit_name"]),
            )

    def test_scheduled_event_uses_circuit_scraped_from_f1_page(self):
        races = pd.DataFrame(
            {
                "race_id": ["Abu Dhabi_2025"],
                "season_year": [2025],
                "round": [24],
                "circuit_name": ["Yas Marina Circuit"],
            }
        )
        schedule = pd.DataFrame(
            {
                "season_year": [2026],
                "round_number": [23],
                "event_name": ["Abu Dhabi Grand Prix"],
                "country": ["United Arab Emirates"],
                "location": ["Abu Dhabi"],
                "event_date": [pd.Timestamp("2026-11-21")],
            }
        )
        event_circuits = pd.DataFrame(
            {
                "season_year": [2026],
                "round_number": [23],
                "circuit_name": ["Yas Marina Circuit"],
            }
        )

        result = TransformRace._append_scheduled_races(
            races, schedule, event_circuits
        )

        self.assertEqual(
            result.loc[result["round"] == 23, "circuit_name"].iloc[0],
            "Yas Marina Circuit",
        )

    def test_scheduled_race_without_scraped_circuit_name_is_skipped(self):
        schedule = pd.DataFrame(
            {
                "season_year": [2026],
                "round_number": [23],
                "event_name": ["Abu Dhabi Grand Prix"],
                "country": ["United Arab Emirates"],
                "location": ["Abu Dhabi"],
                "event_date": [pd.Timestamp("2026-11-21")],
            }
        )

        with self.assertLogs("f1.transform", level="WARNING"):
            result = TransformRace._append_scheduled_races(
                pd.DataFrame(columns=["season_year", "round", "race_id"]),
                schedule,
                pd.DataFrame(
                    columns=["season_year", "round_number", "circuit_name"]
                ),
            )

        self.assertTrue(result.empty)


if __name__ == "__main__":
    unittest.main()
