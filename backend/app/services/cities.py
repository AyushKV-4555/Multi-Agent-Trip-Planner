"""The 56 supported Indian destinations, loaded from the curated reference data."""

import difflib
import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).resolve().parents[1] / "knowledge" / "data"

AIRPORT_REACH_KM = 150  # a city without an airport uses the nearest one within this distance
STATION_REACH_KM = 120


@dataclass(frozen=True)
class Point:
    code: str
    name: str
    lat: float
    lon: float


@dataclass(frozen=True)
class City:
    id: str
    name: str
    state: str
    lat: float
    lon: float
    tier: str  # metro / large / medium / small
    terrain: str
    cost_index: float
    tags: tuple[str, ...]
    areas: tuple[str, ...]
    airport: Point | None = None
    station: Point | None = None
    aliases: tuple[str, ...] = field(default=())

    @property
    def island(self) -> bool:
        return self.terrain == "island"


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def distance_km(a: City, b: City) -> float:
    return haversine_km(a.lat, a.lon, b.lat, b.lon)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


class CityDirectory:
    def __init__(self) -> None:
        raw_cities, airports, stations = [], [], []
        for name in ("cities.json", "cities_added.json"):
            data = json.loads((DATA / name).read_text(encoding="utf-8"))
            raw_cities += data["cities"]
            airports += data.get("standalone_airports", [])
            stations += data.get("standalone_stations", [])

        def point(p: dict | None) -> Point | None:
            return Point(p["code"], p["name"], p["lat"], p["lon"]) if p else None

        airports = [point(a) for a in airports] + [point(c["airport"]) for c in raw_cities if c.get("airport")]
        stations = [point(s) for s in stations] + [point(c["station"]) for c in raw_cities if c.get("station")]

        def nearest(c: dict, points: list[Point], reach: float) -> Point | None:
            best = min(points, key=lambda p: haversine_km(c["lat"], c["lon"], p.lat, p.lon))
            return best if haversine_km(c["lat"], c["lon"], best.lat, best.lon) <= reach else None

        self._by_id: dict[str, City] = {}
        self._lookup: dict[str, str] = {}
        for c in raw_cities:
            city = City(
                id=c["id"], name=c["name"], state=c["state"], lat=c["lat"], lon=c["lon"],
                tier=c["tier"], terrain=c["terrain"], cost_index=c["cost_index"],
                tags=tuple(c["tags"]), areas=tuple(a["name"] for a in c["areas"]),
                airport=point(c.get("airport")) or nearest(c, airports, AIRPORT_REACH_KM),
                station=point(c.get("station")) or nearest(c, stations, STATION_REACH_KM),
                aliases=tuple(c.get("aliases", [])),
            )
            self._by_id[city.id] = city
            for key in (city.id, city.name, *city.aliases):
                self._lookup.setdefault(_norm(key), city.id)

    def get(self, city_id: str | None) -> City | None:
        return self._by_id.get(city_id or "")

    def all(self) -> list[City]:
        return sorted(self._by_id.values(), key=lambda c: c.name)

    def find(self, text: str | None) -> City | None:
        """Match a name as people write it: "Bombay", "bengaluru", "Ooty", "goa trip"."""
        if not text:
            return None
        key = _norm(text)
        if key in self._lookup:
            return self._by_id[self._lookup[key]]
        for word in key.split():  # "north goa", "ooty hills"
            if word in self._lookup and len(word) > 2:
                return self._by_id[self._lookup[word]]
        close = difflib.get_close_matches(key, self._lookup.keys(), n=1, cutoff=0.85)
        return self._by_id[self._lookup[close[0]]] if close else None


@lru_cache
def get_cities() -> CityDirectory:
    return CityDirectory()
