import unittest

import pandas as pd

from f1.load import IdResolver, resolve_fk


class DriverNumberLookupTests(unittest.TestCase):
    def setUp(self):
        self.drivers = pd.DataFrame(
            {
                "first_name": ["Charles", "Arthur"],
                "last_name": ["Leclerc", "Leclerc"],
                "driver_code": ["LEC", "LEC"],
                "driver_id": [1, 2],
            }
        )

        class Writer:
            def read(inner_self, table_name, columns):
                return self.drivers[columns].copy()

        self.ids = IdResolver(Writer())

    def test_lookup_and_join_disambiguate_shared_codes_by_number(self):
        tire_rows = pd.DataFrame(
            {
                "race_id": ["race-2024", "race-2024"],
                "driver_number": ["16", "38"],
                "driver_name": ["Charles Leclerc", "Arthur Leclerc"],
                "driver_code": ["LEC", "LEC"],
            }
        )

        lookup = self.ids.race_driver_lookup(tire_rows)
        joined = resolve_fk(
            tire_rows, lookup, ["race_id", "driver_number"], "driver_id"
        )

        self.assertEqual(joined["driver_id"].tolist(), [1, 2])
        self.assertEqual(lookup["driver_number"].tolist(), ["16", "38"])

    def test_lookup_rejects_one_number_mapping_to_multiple_drivers(self):
        tire_rows = pd.DataFrame(
            {
                "race_id": ["race-2024", "race-2024"],
                "driver_number": ["16", "16"],
                "driver_name": ["Charles Leclerc", "Arthur Leclerc"],
                "driver_code": ["LEC", "LEC"],
            }
        )

        with self.assertRaisesRegex(ValueError, "Race driver numbers"):
            self.ids.race_driver_lookup(tire_rows)

    def test_tire_missing_name_uses_same_weekend_car_number(self):
        tire_rows = pd.DataFrame(
            {
                "race_id": ["r", "r"],
                "session_type": ["practice_2", "practice_1"],
                "driver_number": ["16", "16"],
                "driver_name": ["Charles Leclerc", None],
                "driver_code": ["LEC", "LEC"],
            }
        )

        resolved = self.ids.with_tire_driver_id(tire_rows)

        self.assertEqual(resolved["driver_id"].tolist(), [1, 1])

    def test_tire_unmatched_practice_1_rows_are_skipped(self):
        tire_rows = pd.DataFrame(
            {
                "race_id": ["r", "r"],
                "session_type": ["practice_1", "practice_1"],
                "driver_number": ["16", "1"],
                "driver_name": ["Charles Leclerc", "Unknown Rookie"],
                "driver_code": ["LEC", "UNK"],
            }
        )

        with self.assertLogs("f1.load", level="WARNING"):
            resolved = self.ids.with_tire_driver_id(tire_rows)

        self.assertEqual(resolved["driver_id"].tolist(), [1])

    def test_tire_unmatched_rows_outside_practice_1_still_fail(self):
        tire_rows = pd.DataFrame(
            {
                "race_id": ["r"],
                "session_type": ["race"],
                "driver_number": ["1"],
                "driver_name": ["Unknown Rookie"],
                "driver_code": ["UNK"],
            }
        )

        with self.assertRaisesRegex(ValueError, "tire driver"):
            self.ids.with_tire_driver_id(tire_rows)

    def test_tire_name_wins_over_a_wrong_fastf1_code(self):
        # Hungary 2023 FP1: FastF1 labels Leclerc's #16 laps "BRO"; Browning
        # (BRO) did not drive. The name from the session results is right.
        self.drivers.loc[len(self.drivers)] = ["Luke", "Browning", "BRO", 3]
        tire_rows = pd.DataFrame(
            {
                "race_id": ["r"],
                "session_type": ["practice_1"],
                "driver_number": ["16"],
                "driver_name": ["Charles Leclerc"],
                "driver_code": ["BRO"],
            }
        )

        with self.assertLogs("f1.load", level="INFO") as logs:
            resolved = self.ids.with_tire_driver_id(tire_rows)

        self.assertEqual(resolved["driver_id"].tolist(), [1])
        self.assertTrue(any("lap code differs" in line for line in logs.output))

    def test_tire_fastf1_only_code_matches_by_name(self):
        # FastF1 uses LEL for Arthur Leclerc; the F1 site (driver table) uses LEC.
        tire_rows = pd.DataFrame(
            {
                "race_id": ["r"],
                "session_type": ["practice_1"],
                "driver_number": ["39"],
                "driver_name": ["Arthur Leclerc"],
                "driver_code": ["LEL"],
            }
        )

        resolved = self.ids.with_tire_driver_id(tire_rows)

        self.assertEqual(resolved["driver_id"].tolist(), [2])


if __name__ == "__main__":
    unittest.main()
