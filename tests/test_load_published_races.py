import unittest

import pandas as pd

from f1.load import IdResolver


class PublishedRaceIdTests(unittest.TestCase):
    def setUp(self):
        races = pd.DataFrame(
            {
                "race_id": ["Qatar_2026", "Las Vegas_2026"],
                "season_year": [2026, 2026],
                "round": [22, 21],
            }
        )

        class Writer:
            def read(inner_self, table_name, columns):
                return races[columns].copy()

        self.ids = IdResolver(Writer())

    def test_rounds_after_latest_loaded_race_are_skipped(self):
        rows = pd.DataFrame({"season_year": [2026, 2026], "round": [22, 23]})

        with self.assertLogs("f1.load", level="WARNING"):
            result = self.ids.with_published_race_id(rows)

        self.assertEqual(result["race_id"].tolist(), ["Qatar_2026"])

    def test_gap_inside_a_season_still_fails(self):
        rows = pd.DataFrame({"season_year": [2026], "round": [5]})

        with self.assertRaisesRegex(ValueError, "failed to resolve race_id"):
            self.ids.with_published_race_id(rows)


if __name__ == "__main__":
    unittest.main()
