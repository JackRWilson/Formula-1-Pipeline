import unittest
from unittest.mock import patch

import pandas as pd

from f1.extract import ExtractPhoton


class ExtractPhotonTests(unittest.TestCase):
    @patch("f1.extract.upload_df_to_blob")
    @patch("f1.extract.get_location_data")
    @patch.object(ExtractPhoton, "_load_existing_locations")
    def test_uses_canonical_aliases_and_curated_historic_coordinates(
        self, load_existing, get_location_data, upload
    ):
        load_existing.return_value = pd.DataFrame(
            columns=[
                "original_name",
                "cleaned_name",
                "city",
                "country",
                "latitude",
                "longitude",
                "elevation",
            ]
        )
        get_location_data.return_value = {
            "latitude": 34.8436092,
            "longitude": 136.5342313,
            "elevation": 50,
        }
        circuits = pd.DataFrame(
            {
                "name": [
                    "Caesars Palace Grand Prix Circuit",
                    "Suzuka International Racing Course *",
                    "TI Circuit Aida",
                ],
                "location": ["Paradise", "Suzuka", "Mimasaka"],
                "country": ["United States", "Japan", "Japan"],
            }
        )

        with patch("f1.extract.print_progress_bar"):
            result = ExtractPhoton().extract(circuits)

        self.assertEqual(
            [call.args[0] for call in get_location_data.call_args_list],
            ["Suzuka Circuit", "Okayama International Circuit"],
        )
        indexed = result.set_index("cleaned_name")
        caesars = indexed.loc["Caesars Palace Grand Prix Circuit"]
        self.assertAlmostEqual(caesars["latitude"], 36.1223611111)
        self.assertAlmostEqual(caesars["longitude"], -115.1755277778)
        self.assertTrue(pd.isna(caesars["elevation"]))
        self.assertEqual(len(result), 3)
        upload.assert_called_once()

    @patch("f1.extract.upload_df_to_blob")
    @patch("f1.extract.get_location_data")
    @patch.object(ExtractPhoton, "_load_existing_locations")
    def test_retries_existing_location_rows_without_coordinates(
        self, load_existing, get_location_data, _
    ):
        load_existing.return_value = pd.DataFrame(
            [
                {
                    "original_name": "TI Circuit Aida",
                    "cleaned_name": "TI Circuit Aida",
                    "city": "Mimasaka",
                    "country": "Japan",
                    "latitude": None,
                    "longitude": None,
                    "elevation": None,
                }
            ]
        )
        get_location_data.return_value = {
            "latitude": 34.9142149,
            "longitude": 134.2202531,
            "elevation": 200,
        }
        circuits = pd.DataFrame(
            {
                "name": ["TI Circuit Aida"],
                "location": ["Mimasaka"],
                "country": ["Japan"],
            }
        )

        with patch("f1.extract.print_progress_bar"):
            result = ExtractPhoton().extract(circuits)

        get_location_data.assert_called_once()
        self.assertEqual(len(result), 1)
        self.assertAlmostEqual(result.iloc[0]["latitude"], 34.9142149)


if __name__ == "__main__":
    unittest.main()
