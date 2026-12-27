import unittest
from unittest.mock import patch

import pandas as pd

from f1.transform import TransformQualResult


def entrants(session_type: str, *codes: str) -> pd.DataFrame:
    return pd.DataFrame(
        {
            "race_id": "Spain_2026",
            "round": 14,
            "session_type": session_type,
            "driver_name": [f"Driver {code}" for code in codes],
            "driver_code": codes,
            "constructor_name": "Team",
        }
    )


class AbsentQualifierTests(unittest.TestCase):
    @patch("f1.transform.get_blob")
    @patch("f1.transform.get_blob_container_client")
    @patch("f1.transform.list_blobs")
    def test_adds_missing_drivers_by_whether_they_drove(self, blobs, _client, get_blob):
        blobs.return_value = pd.DataFrame(
            {
                "blob_name": ["laps"],
                "year": [2026],
                "round": [14],
                "session": ["qualifying"],
                "kind": ["laps"],
            }
        )
        get_blob.return_value = pd.DataFrame(
            {"Driver": ["AAA", "XXX"], "DriverName": ["Driver AAA", "Driver BBB"]}
        )
        qualifying = entrants("qualifying", "AAA").drop(columns="round")
        qualifying["qualifying_position"] = pd.array([1], dtype="Int64")
        qualifying["qualifying_laps"] = pd.array([9], dtype="Int64")
        qualifying["qualifying_status"] = "CLAS"

        result = TransformQualResult().add_absent_drivers(
            qualifying,
            entrants("race", "AAA", "BBB"),
            # No sprint qualifying results yet, so nobody is absent from it
            pd.concat([entrants("race", "AAA", "CCC"), entrants("sprint", "DDD")]),
        )

        status = result.set_index("driver_code")["qualifying_status"].to_dict()
        self.assertEqual(status, {"AAA": "CLAS", "BBB": "NC", "CCC": "DNS"})
        self.assertTrue(result["qualifying_position"].iloc[1:].isna().all())


if __name__ == "__main__":
    unittest.main()
