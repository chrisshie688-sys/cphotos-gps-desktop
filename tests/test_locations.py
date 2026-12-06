from __future__ import annotations

import unittest

from cphotos_gps.locations import CityLocationResolver


CITIES = [
    {
        "name": "Taipei",
        "latitude": 25.0375,
        "longitude": 121.5637,
        "countrycode": "TW",
        "alternatenames": ["Taipei", "台北", "台北市", "臺北市"],
    },
    {
        "name": "Tokyo",
        "latitude": 35.6895,
        "longitude": 139.6917,
        "countrycode": "JP",
        "alternatenames": ["Tokyo", "东京", "東京", "東京都"],
    },
    {
        "name": "New York City",
        "latitude": 40.7128,
        "longitude": -74.006,
        "countrycode": "US",
        "alternatenames": ["New York City", "纽约", "紐約", "紐約市"],
    },
]

COUNTRIES = {
    "TW": {"name": "Taiwan"},
    "JP": {"name": "Japan"},
    "US": {"name": "United States"},
}


class CityLocationResolverTests(unittest.TestCase):
    def test_resolves_nearest_city_and_caches_rounded_coordinate(self) -> None:
        resolver = CityLocationResolver(cities=CITIES, countries=COUNTRIES)

        first = resolver.resolve(25.033, 121.5654)
        second = resolver.resolve(25.03304, 121.56536)

        self.assertEqual(first["city"], "臺北")
        self.assertEqual(first["city_english"], "Taipei")
        self.assertEqual(first["language"], "zh-Hant")
        self.assertEqual(first["country"], "Taiwan")
        self.assertLess(first["distance_km"], 1)
        self.assertIs(first, second)

    def test_annotation_prefers_draft_coordinates_over_original_gps(self) -> None:
        resolver = CityLocationResolver(cities=CITIES, countries=COUNTRIES)
        item = {
            "has_gps": True,
            "latitude": 25.033,
            "longitude": 121.5654,
            "draft_latitude": 35.6762,
            "draft_longitude": 139.6503,
        }

        resolver.annotate([item])

        self.assertEqual(item["location_city"], "東京")
        self.assertEqual(item["location_city_english"], "Tokyo")
        self.assertEqual(item["location_language"], "zh-Hant")
        self.assertEqual(item["location_source"], "geonames-nearest-city")

    def test_user_selected_draft_label_overrides_nearest_large_city(self) -> None:
        resolver = CityLocationResolver(
            cities=[
                {
                    "name": "Salzburg",
                    "latitude": 47.8095,
                    "longitude": 13.055,
                    "countrycode": "AT",
                    "alternatenames": ["Salzburg", "薩爾斯堡"],
                }
            ],
            countries={"AT": {"name": "Austria"}},
        )
        item = {
            "has_gps": False,
            "latitude": None,
            "longitude": None,
            "draft_latitude": 47.562170,
            "draft_longitude": 13.648670,
            "draft_location_label": "哈爾施塔特",
            "draft_location_detail": "Hallstatt, Oberösterreich, Österreich",
        }

        resolver.annotate([item])

        self.assertEqual(item["location_label"], "哈爾施塔特")
        self.assertEqual(item["location_source"], "draft-selected-place")

    def test_far_location_is_marked_as_near_city(self) -> None:
        resolver = CityLocationResolver(
            cities=[CITIES[0]],
            countries=COUNTRIES,
        )

        result = resolver.resolve(23.0, 121.0)

        self.assertEqual(result["label"], "近 臺北")

    def test_falls_back_to_an_ascii_english_name(self) -> None:
        resolver = CityLocationResolver(
            cities=[
                {
                    "name": "München",
                    "latitude": 48.1374,
                    "longitude": 11.5755,
                    "countrycode": "DE",
                    "alternatenames": ["Muenchen", "Munich"],
                }
            ],
            countries={"DE": {"name": "Germany"}},
        )

        result = resolver.resolve(48.1374, 11.5755)

        self.assertEqual(result["city"], "Munchen")
        self.assertEqual(result["city_english"], "Munchen")
        self.assertEqual(result["language"], "en")

    def test_each_adjacent_gps_value_creates_a_new_color_group(self) -> None:
        resolver = CityLocationResolver(cities=CITIES, countries=COUNTRIES)
        items = [
            {"has_gps": True, "latitude": 25.0330, "longitude": 121.5654},
            {"has_gps": True, "latitude": 25.0330, "longitude": 121.5654},
            {"has_gps": True, "latitude": 25.0360, "longitude": 121.5654},
            {"has_gps": False, "latitude": None, "longitude": None},
            {"has_gps": True, "latitude": 25.0360, "longitude": 121.5654},
        ]

        resolver.annotate(items)

        self.assertEqual(items[0]["location_group"], 0)
        self.assertEqual(items[1]["location_group"], 0)
        self.assertFalse(items[1]["location_changed_from_previous"])
        self.assertEqual(items[2]["location_group"], 1)
        self.assertTrue(items[2]["location_changed_from_previous"])
        self.assertNotIn("location_group", items[3])
        self.assertEqual(items[4]["location_group"], 2)
        self.assertFalse(items[4]["location_changed_from_previous"])


if __name__ == "__main__":
    unittest.main()
