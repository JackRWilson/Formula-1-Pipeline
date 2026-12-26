import unittest

import pandas as pd

from f1.transform import TransformRaceControlSummary


class RaceControlFlagTests(unittest.TestCase):
    def test_session_without_any_flags_is_kept_with_zero_counts(self):
        df = pd.DataFrame(
            {
                "season_year": [2025, 2025, 2025],
                "round_number": [20, 20, 20],
                "session_name": ["practice_1", "practice_1", "race"],
                "Flag": [None, float("nan"), "YELLOW"],
            }
        )
        df["flag_norm"] = TransformRaceControlSummary._normalize_flags(df["Flag"])

        counts = TransformRaceControlSummary._count_flags(df)

        self.assertEqual(len(counts), 2)
        self.assertEqual(counts.loc[(2025, 20, "practice_1")].sum(), 0)
        self.assertEqual(counts.loc[(2025, 20, "race"), "yellow_flag_count"], 1)


if __name__ == "__main__":
    unittest.main()
