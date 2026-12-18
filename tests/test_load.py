import unittest

import pandas as pd

from f1.load import LoadDatabase, Loader


class LoaderTests(unittest.TestCase):
    def test_join_fk_maps_keys_to_database_ids(self):
        source = pd.DataFrame({"driver_code": ["VER", "HAM"]})
        ids = pd.DataFrame(
            {"driver_code": ["VER", "HAM"], "driver_id": [1, 2]}
        )

        result = Loader(None)._join_fk(source, ids, ["driver_code"], "driver_id")

        self.assertEqual(result["driver_id"].tolist(), [1, 2])

    def test_join_fk_fails_when_a_foreign_key_is_missing(self):
        source = pd.DataFrame({"driver_code": ["UNKNOWN"]})
        ids = pd.DataFrame({"driver_code": ["VER"], "driver_id": [1]})

        with self.assertRaisesRegex(ValueError, "failed to resolve driver_id"):
            Loader(None)._join_fk(source, ids, ["driver_code"], "driver_id")

    def test_join_fk_rejects_ambiguous_lookup_keys(self):
        source = pd.DataFrame({"driver_code": ["VER"]})
        ids = pd.DataFrame(
            {"driver_code": ["VER", "VER"], "driver_id": [1, 2]}
        )

        with self.assertRaisesRegex(ValueError, "Lookup for"):
            Loader(None)._join_fk(source, ids, ["driver_code"], "driver_id")

    def test_join_people_resolves_reused_codes_by_name_and_code(self):
        source = pd.DataFrame(
            {
                "driver_name": ["Michael Schumacher", "Mick Schumacher"],
                "driver_code": ["MSC", "MSC"],
                "constructor_name": ["Ferrari", "Haas"],
            }
        )
        driver_ids = pd.DataFrame(
            {
                "driver_name": ["Michael Schumacher", "Mick Schumacher"],
                "driver_code": ["MSC", "MSC"],
                "driver_id": [1, 2],
            }
        )
        constructor_ids = pd.DataFrame(
            {"constructor_name": ["Ferrari", "Haas"], "constructor_id": [10, 20]}
        )

        result = LoadDatabase(None)._join_people(source, driver_ids, constructor_ids)

        self.assertEqual(result["driver_id"].tolist(), [1, 2])

    def test_race_driver_lookup_disambiguates_reused_codes_by_race(self):
        driver_ids = pd.DataFrame(
            {
                "driver_name": ["Michael Schumacher", "Mick Schumacher"],
                "driver_code": ["MSC", "MSC"],
                "driver_id": [1, 2],
            }
        )
        results = pd.DataFrame(
            {
                "race_id": ["race-2006", "race-2022"],
                "driver_name": ["Michael Schumacher", "Mick Schumacher"],
                "driver_code": ["MSC", "MSC"],
            }
        )

        lookup = LoadDatabase(None)._race_driver_lookup(driver_ids, results)

        self.assertEqual(lookup["driver_id"].tolist(), [1, 2])

    def test_race_driver_lookup_rejects_ambiguous_race_code(self):
        driver_ids = pd.DataFrame(
            {
                "driver_name": ["Michael Schumacher", "Mick Schumacher"],
                "driver_code": ["MSC", "MSC"],
                "driver_id": [1, 2],
            }
        )
        results = pd.DataFrame(
            {
                "race_id": ["race-2022", "race-2022"],
                "driver_name": ["Michael Schumacher", "Mick Schumacher"],
                "driver_code": ["MSC", "MSC"],
            }
        )

        with self.assertRaisesRegex(ValueError, "map to multiple drivers"):
            LoadDatabase(None)._race_driver_lookup(driver_ids, results)


if __name__ == "__main__":
    unittest.main()
