import unittest

import pandas as pd

from f1.extract import ExtractFastF1
from f1.transform import TransformDriverSessionTirePerformance


class TireDriverNumberTests(unittest.TestCase):
    def test_fastf1_laps_keep_number_and_match_full_name(self):
        laps = pd.DataFrame(
            {
                "Driver": ["LEC", "LEC"],
                "DriverNumber": [16, 38],
            }
        )
        results = pd.DataFrame(
            {
                "DriverNumber": ["16", "38"],
                "FullName": ["Charles Leclerc", "Arthur Leclerc"],
            }
        )

        enriched = ExtractFastF1._attach_driver_names_to_laps(laps, results)

        self.assertEqual(enriched["DriverNumber"].tolist(), ["16", "38"])
        self.assertEqual(
            enriched["DriverName"].tolist(), ["Charles Leclerc", "Arthur Leclerc"]
        )

    def test_tire_lap_rows_preserve_number_as_string(self):
        laps = pd.DataFrame(
            {
                "Driver": ["LEC", "LEC"],
                "DriverNumber": [16, 38],
                "DriverName": ["Charles Leclerc", "Arthur Leclerc"],
                "LapTime": [pd.Timedelta("90s"), pd.Timedelta("91s")],
                "TrackStatus": ["1", "1"],
                "PitOutTime": [pd.NaT, pd.NaT],
                "PitInTime": [pd.NaT, pd.NaT],
                "IsAccurate": [True, True],
            }
        )

        clean = TransformDriverSessionTirePerformance._filter_clean_laps(laps)

        self.assertEqual(clean["driver_number"].tolist(), ["16", "38"])
        self.assertEqual(
            clean["driver_name"].tolist(), ["Charles Leclerc", "Arthur Leclerc"]
        )


if __name__ == "__main__":
    unittest.main()
