from __future__ import annotations

import math
import re
import threading
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, MutableMapping
from typing import Any

from opencc import OpenCC


_HAN_LABEL = re.compile(r"^[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\s·・-]+$")
_ASCII_LABEL = re.compile(r"^[A-Za-z][A-Za-z0-9 .,'’()/-]*$")


class CityLocationResolver:
    """Resolve coordinates to a nearby city without transmitting GPS data."""

    def __init__(
        self,
        *,
        cities: Iterable[Mapping[str, Any]] | None = None,
        countries: Mapping[str, Mapping[str, Any]] | None = None,
        cell_size: float = 2.0,
    ) -> None:
        self.cell_size = max(0.5, min(float(cell_size), 5.0))
        self._lock = threading.RLock()
        self._grid: dict[tuple[int, int], list[dict[str, Any]]] | None = None
        self._all_cities: list[dict[str, Any]] = []
        self._countries: dict[str, str] = {}
        self._cache: dict[tuple[float, float], dict[str, Any] | None] = {}
        self._city_name_cache: dict[object, tuple[str, str, str]] = {}
        self._traditional_chinese = OpenCC("s2twp")
        self._load_error: str | None = None
        if cities is not None:
            self._build(cities, countries or {})

    @property
    def available(self) -> bool:
        self._ensure_loaded()
        return self._grid is not None

    @property
    def load_error(self) -> str | None:
        self._ensure_loaded()
        return self._load_error

    def annotate(self, items: Iterable[MutableMapping[str, Any]]) -> None:
        previous_coordinates: tuple[float, float] | None = None
        location_group = -1
        for item in items:
            latitude = item.get("draft_latitude")
            longitude = item.get("draft_longitude")
            if latitude is None or longitude is None:
                if not item.get("has_gps"):
                    previous_coordinates = None
                    continue
                latitude = item.get("latitude")
                longitude = item.get("longitude")
            try:
                coordinates = (float(latitude), float(longitude))
            except (TypeError, ValueError):
                previous_coordinates = None
                continue
            if not (-90 <= coordinates[0] <= 90 and -180 <= coordinates[1] <= 180):
                previous_coordinates = None
                continue
            changed = previous_coordinates is not None and coordinates != previous_coordinates
            if previous_coordinates is None or changed:
                location_group += 1
            item["location_group"] = location_group
            item["location_changed_from_previous"] = changed
            previous_coordinates = coordinates

            place = self.resolve(*coordinates)
            if place is not None:
                item.update(
                    {
                        "location_city": place["city"],
                        "location_city_english": place["city_english"],
                        "location_language": place["language"],
                        "location_country": place["country"],
                        "location_country_code": place["country_code"],
                        "location_distance_km": place["distance_km"],
                        "location_label": place["label"],
                        "location_source": "geonames-nearest-city",
                    }
                )
            # A place explicitly chosen by the user is the authoritative label
            # for a draft.  GeoNames remains only a fallback for legacy drafts
            # and original photo GPS coordinates.
            draft_label = str(item.get("draft_location_label") or "").strip()
            if draft_label:
                item["location_label"] = draft_label
                item["location_source"] = "draft-selected-place"

    def resolve(self, latitude: object, longitude: object) -> dict[str, Any] | None:
        try:
            lat = float(latitude)
            lon = float(longitude)
        except (TypeError, ValueError):
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        key = (round(lat, 3), round(lon, 3))
        with self._lock:
            if key in self._cache:
                return self._cache[key]
            self._ensure_loaded()
            if self._grid is None:
                self._cache[key] = None
                return None
            city = self._nearest_city(lat, lon)
            if city is None:
                self._cache[key] = None
                return None
            distance = self._haversine_km(
                lat,
                lon,
                float(city["latitude"]),
                float(city["longitude"]),
            )
            city_name, city_english, language = self._display_city_names(city)
            country_code = str(city.get("countrycode") or "").upper()
            result = {
                "city": city_name,
                "city_english": city_english,
                "language": language,
                "country": self._countries.get(country_code, country_code),
                "country_code": country_code,
                "distance_km": round(distance, 1),
                "label": city_name if distance <= 75 else f"近 {city_name}",
            }
            self._cache[key] = result
            return result

    def _ensure_loaded(self) -> None:
        if self._grid is not None or self._load_error is not None:
            return
        with self._lock:
            if self._grid is not None or self._load_error is not None:
                return
            try:
                import geonamescache

                cache = geonamescache.GeonamesCache(min_city_population=15000)
                self._build(cache.get_cities().values(), cache.get_countries())
            except Exception as error:  # pragma: no cover - environment-specific fallback
                self._load_error = str(error)

    def _build(
        self,
        cities: Iterable[Mapping[str, Any]],
        countries: Mapping[str, Mapping[str, Any]],
    ) -> None:
        grid: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
        all_cities: list[dict[str, Any]] = []
        for source in cities:
            try:
                latitude = float(source["latitude"])
                longitude = float(source["longitude"])
                name = str(source["name"]).strip()
            except (KeyError, TypeError, ValueError):
                continue
            if not name or not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
                continue
            city = dict(source)
            city["latitude"] = latitude
            city["longitude"] = longitude
            grid[self._cell(latitude, longitude)].append(city)
            all_cities.append(city)
        if not all_cities:
            self._load_error = "GeoNames city dataset is empty"
            return
        self._countries = {
            str(code).upper(): str(value.get("name") or code)
            for code, value in countries.items()
        }
        self._city_name_cache.clear()
        self._all_cities = all_cities
        self._grid = dict(grid)
        self._load_error = None

    def _cell(self, latitude: float, longitude: float) -> tuple[int, int]:
        return (
            math.floor(latitude / self.cell_size),
            math.floor(longitude / self.cell_size),
        )

    def _nearest_city(self, latitude: float, longitude: float) -> dict[str, Any] | None:
        assert self._grid is not None
        base_lat, base_lon = self._cell(latitude, longitude)
        candidates: list[dict[str, Any]] = []
        first_radius: int | None = None
        for radius in range(0, 9):
            for lat_cell in range(base_lat - radius, base_lat + radius + 1):
                for lon_cell in range(base_lon - radius, base_lon + radius + 1):
                    if radius and max(abs(lat_cell - base_lat), abs(lon_cell - base_lon)) != radius:
                        continue
                    candidates.extend(self._grid.get((lat_cell, lon_cell), ()))
            if candidates and first_radius is None:
                first_radius = radius
            if first_radius is not None and radius >= first_radius + 1:
                break
        if not candidates:
            candidates = self._all_cities
        return min(
            candidates,
            key=lambda city: self._haversine_km(
                latitude,
                longitude,
                float(city["latitude"]),
                float(city["longitude"]),
            ),
            default=None,
        )

    def _display_city_names(self, city: Mapping[str, Any]) -> tuple[str, str, str]:
        cache_key = city.get("geonameid") or (
            city.get("name"),
            city.get("countrycode"),
            city.get("latitude"),
            city.get("longitude"),
        )
        cached = self._city_name_cache.get(cache_key)
        if cached is not None:
            return cached

        english = self._english_city_name(city)
        chinese = self._traditional_chinese_city_name(city)
        result = (chinese, english, "zh-Hant") if chinese else (english, english, "en")
        self._city_name_cache[cache_key] = result
        return result

    def _traditional_chinese_city_name(self, city: Mapping[str, Any]) -> str | None:
        candidates: set[str] = set()
        for value in city.get("alternatenames") or ():
            label = str(value).strip()
            if not label or not _HAN_LABEL.fullmatch(label):
                continue
            if sum(1 for character in label if self._is_han(character)) < 2:
                continue
            converted = self._traditional_chinese.convert(label).strip()
            if converted:
                candidates.add(converted)
        if not candidates:
            return None
        administrative_suffixes = ("市", "縣", "区", "區", "省", "州", "都", "府")
        return min(
            candidates,
            key=lambda value: (
                value.endswith(administrative_suffixes),
                sum(1 for character in value if self._is_han(character)),
                len(value),
                value,
            ),
        )

    @staticmethod
    def _english_city_name(city: Mapping[str, Any]) -> str:
        primary = str(city.get("name") or "").strip()
        if primary.isascii() and _ASCII_LABEL.fullmatch(primary):
            return primary

        latin = "".join(
            character
            for character in unicodedata.normalize("NFKD", primary)
            if not unicodedata.combining(character)
        )
        if latin.isascii() and _ASCII_LABEL.fullmatch(latin):
            return latin

        alternatives = {
            str(value).strip()
            for value in city.get("alternatenames") or ()
            if str(value).strip().isascii() and _ASCII_LABEL.fullmatch(str(value).strip())
        }
        if alternatives:
            return min(
                alternatives,
                key=lambda value: (
                    value.isupper(),
                    value.islower(),
                    len(value),
                    value.casefold(),
                ),
            )

        return latin or primary

    @staticmethod
    def _is_han(character: str) -> bool:
        codepoint = ord(character)
        return (
            0x3400 <= codepoint <= 0x4DBF
            or 0x4E00 <= codepoint <= 0x9FFF
            or 0xF900 <= codepoint <= 0xFAFF
        )

    @staticmethod
    def _haversine_km(
        latitude_a: float,
        longitude_a: float,
        latitude_b: float,
        longitude_b: float,
    ) -> float:
        lat_a = math.radians(latitude_a)
        lat_b = math.radians(latitude_b)
        delta_lat = lat_b - lat_a
        delta_lon = math.radians(longitude_b - longitude_a)
        value = (
            math.sin(delta_lat / 2) ** 2
            + math.cos(lat_a) * math.cos(lat_b) * math.sin(delta_lon / 2) ** 2
        )
        return 6371.0088 * 2 * math.asin(min(1.0, math.sqrt(value)))
