import unittest

import numpy as np
import pandas as pd

from f1.predictions.features import FORM, PRACTICE, RACE_PRACTICE, build_features
from f1.predictions.model import predict_round
from f1.predictions.run import lineup

DRIVERS, ROUNDS = 10, 12


def make_frames() -> dict[str, pd.DataFrame]:
    """Two seasons in which driver 1 is always fastest and driver 10 slowest.

    Every fourth round, whoever is last retires.
    """
    rng = np.random.default_rng(1)
    results, qualifying, grids, practice, stints = [], [], [], [], []
    for season in (2024, 2025):
        for number in range(1, ROUNDS + 1):
            pace = np.arange(DRIVERS) + rng.normal(0, 0.8, DRIVERS)
            order = pace.argsort().argsort() + 1
            for i in range(DRIVERS):
                key = {"season_year": season, "round": number, "driver_id": i + 1}
                team = {"team": f"Team {i // 2}"}
                lap = 80 + pace[i] / 10
                qualifying.append(
                    {**key, **team, "session_type": "qualifying", "q1_seconds": lap,
                     "q2_seconds": None, "q3_seconds": None,
                     "qualifying_position": order[i]}
                )
                out = number % 4 == 0 and order[i] == DRIVERS
                results.append(
                    {**key, **team, "session_type": "race",
                     "finish_position": None if out else order[i],
                     "result_status": "NC" if out else "CLAS",
                     "laps_completed": 10 if out else 50}
                )
                grids.append({**key, "grid_position": order[i]})
                for session in ("practice_1", "practice_2"):
                    practice.append(
                        {**key, **team, "session_type": session, "best_lap_seconds": lap}
                    )
                stints.append(
                    {**key, "session_type": "practice_2", "tire_compound": "SOFT",
                     "lap_count": 8, "avg_pace_seconds": lap + 3}
                )
    return {
        "results": pd.DataFrame(results),
        "qualifying": pd.DataFrame(qualifying),
        "grids": pd.DataFrame(grids),
        "practice": pd.DataFrame(practice),
        "stints": pd.DataFrame(stints),
    }


def last_round(data: pd.DataFrame) -> pd.DataFrame:
    return data[(data["season_year"] == 2025) & (data["round"] == ROUNDS)]


class PredictionTests(unittest.TestCase):
    def test_features_ignore_the_result_they_predict(self):
        frames = make_frames()
        before = last_round(build_features(frames))
        for name, column in (
            ("results", "finish_position"),
            ("qualifying", "qualifying_position"),
        ):
            frame = frames[name]
            target = (frame["season_year"] == 2025) & (frame["round"] == ROUNDS)
            frame.loc[target, column] = frame.loc[target, column].to_numpy()[::-1]
        after = last_round(build_features(frames))

        columns = FORM + PRACTICE + RACE_PRACTICE
        pd.testing.assert_frame_equal(before[columns], after[columns])

    def test_probabilities_are_consistent_and_favour_the_fastest(self):
        data = build_features(make_frames())
        entries = last_round(data)
        for stage, sessions in (("post_practice", 2), ("post_qualifying", 1)):
            with self.subTest(stage=stage):
                out = predict_round(data.drop(entries.index), entries, stage)
                self.assertEqual(out["session_type"].nunique(), sessions)
                for _, session in out.groupby("session_type"):
                    chances = np.array(session["position_probabilities"].tolist())
                    np.testing.assert_allclose(chances.sum(axis=0), 1, atol=0.01)
                    np.testing.assert_allclose(chances.sum(axis=1), 1, atol=0.01)
                    self.assertEqual(
                        sorted(session["predicted_position"]), list(range(1, 11))
                    )
                    best = session.set_index("driver_id")["expected_position"]
                    self.assertLess(best[1], best[10])
                risk = out[out["session_type"] == "race"].set_index("driver_id")
                self.assertLess(
                    risk["dnf_probability"][1], risk["dnf_probability"][10]
                )

    def test_upcoming_round_is_scored_without_any_weekend_data(self):
        frames = make_frames()
        upcoming = lineup(frames, 2025, ROUNDS + 1)
        data = build_features(frames, upcoming)
        entries = data[(data["season_year"] == 2025) & (data["round"] == ROUNDS + 1)]
        history = data[data["race_rank"].notna()]

        self.assertEqual(len(entries), DRIVERS)
        self.assertFalse(entries["has_practice"].any())
        self.assertEqual(len(predict_round(history, entries, "pre_weekend")), 2 * DRIVERS)

    def test_official_grid_replaces_qualifying_order(self):
        frames = make_frames()
        grids = frames["grids"]
        target = (grids["season_year"] == 2025) & (grids["round"] == ROUNDS)
        # Driver 1 gets a penalty; driver 2 starts from the pit lane (not listed).
        grids.loc[target & (grids["driver_id"] == 1), "grid_position"] = 7
        frames["grids"] = grids[~(target & (grids["driver_id"] == 2))]
        with_grid = last_round(build_features(frames)).set_index("driver_id")["grid"]
        frames["grids"] = grids[~target]
        without = last_round(build_features(frames)).set_index("driver_id")

        self.assertAlmostEqual(with_grid[1], 6 / 9)
        self.assertAlmostEqual(with_grid[2], 1)
        self.assertTrue((without["grid"] == without["quali_grid"]).all())

    def test_lineup_prefers_practice_2_over_fp1_stand_ins(self):
        frames = make_frames()
        practice = frames["practice"]
        stand_in = (practice["season_year"] == 2025) & (practice["round"] == ROUNDS)
        stand_in &= (practice["session_type"] == "practice_1") & (
            practice["driver_id"] == 1
        )
        practice.loc[stand_in, "driver_id"] = 99

        self.assertNotIn(99, lineup(frames, 2025, ROUNDS)["driver_id"].tolist())


if __name__ == "__main__":
    unittest.main()
