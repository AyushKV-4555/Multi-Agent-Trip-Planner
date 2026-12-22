"""Distances, road estimates and free-text city resolution."""

import math
import re
from collections.abc import Iterable

from rapidfuzz import fuzz, process

from app.domain.geo import City, CityMatch, CityResolution, Terrain

EARTH_RADIUS_KM = 6371.0

# Road distance ≈ straight line × factor. Hill roads wind far more than plains highways.
ROAD_FACTOR: dict[Terrain, float] = {
    Terrain.PLAIN: 1.25,
    Terrain.DESERT: 1.25,
    Terrain.COASTAL: 1.3,
    Terrain.HILL: 1.45,
    Terrain.MOUNTAIN: 1.45,
    Terrain.ISLAND: 1.3,
}
# Average driving speed (km/h) including traffic and stops.
ROAD_SPEED: dict[Terrain, float] = {
    Terrain.PLAIN: 48,
    Terrain.DESERT: 50,
    Terrain.COASTAL: 42,
    Terrain.HILL: 30,
    Terrain.MOUNTAIN: 26,
    Terrain.ISLAND: 30,
}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def _worst(*terrains: Terrain) -> Terrain:
    return max(terrains, key=lambda t: ROAD_FACTOR[t] * 100 - ROAD_SPEED[t])


def road_km(straight_km: float, *terrains: Terrain) -> int:
    return round(straight_km * ROAD_FACTOR[_worst(*terrains)])


HILLY = {Terrain.HILL, Terrain.MOUNTAIN}
HILL_SECTION_KM = 130  # typical length of the ghat/mountain stretch at a hill-town end


def drive_minutes(road_distance_km: float, *terrains: Terrain) -> int:
    """Door-to-door estimate, rounded up to 5 minutes.

    A long trip to a hill town is mostly highway with a slow mountain stretch at the end
    (Delhi -> Manali), so each hilly endpoint contributes ~130 km at hill speed and the
    rest goes at the flat endpoint's speed.
    """
    flat = [t for t in terrains if t not in HILLY]
    hilly = [t for t in terrains if t in HILLY]
    hill_km = min(road_distance_km, HILL_SECTION_KM * len(hilly))
    flat_speed = min((ROAD_SPEED[t] for t in flat), default=ROAD_SPEED[Terrain.HILL])
    hill_speed = min((ROAD_SPEED[t] for t in hilly), default=flat_speed)
    hours = hill_km / hill_speed + (road_distance_km - hill_km) / flat_speed
    return int(math.ceil((hours * 60 + 10) / 5) * 5)


# ------------------------------------------------------------------ city resolution

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def normalise(text: str) -> str:
    return _NON_ALNUM.sub(" ", text.lower()).strip()


class CityResolver:
    """Resolve 'Bangalore', 'blr', 'banglore', 'Sri Vijaya Puram' to a city.

    Exact matches on id/name/alias/airport code win outright. Otherwise fuzzy matching over
    names and aliases with a *full-string* scorer. (WRatio was tried first and rejected: its
    substring matching resolved "Patna" to Visakhapatnam and "Prayagraj" to Agra, silently
    turning unsupported cities into wrong ones.) Two different cities scoring within a few
    points of each other is reported as ambiguous so the agent asks instead of guessing.
    """

    FUZZY_THRESHOLD = 75.0
    AMBIGUITY_MARGIN = 4.0

    def __init__(self, cities: Iterable[City]) -> None:
        self._cities = {c.id: c for c in cities}
        self._exact: dict[str, str] = {}
        self._fuzzy_keys: list[str] = []
        self._fuzzy_city: list[str] = []
        for city in self._cities.values():
            names = [city.id.replace("_", " "), city.name, *city.aliases]
            if city.airport_code:
                names.append(city.airport_code)
            for name in names:
                key = normalise(name)
                self._exact.setdefault(key, city.id)
                # Short codes like "DEL" fuzzy-match too many things; exact only.
                if len(key) >= 4:
                    self._fuzzy_keys.append(key)
                    self._fuzzy_city.append(city.id)

    def get(self, city_id: str) -> City | None:
        return self._cities.get(city_id)

    @property
    def cities(self) -> list[City]:
        return list(self._cities.values())

    def resolve(self, query: str, limit: int = 3) -> CityResolution:
        key = normalise(query)
        if not key:
            return CityResolution(query=query, best=None)

        if key in self._exact:
            city = self._cities[self._exact[key]]
            return CityResolution(
                query=query, best=CityMatch(city=city, score=100.0, matched_on=key)
            )

        hits = process.extract(key, self._fuzzy_keys, scorer=fuzz.token_sort_ratio, limit=limit * 4)
        best_by_city: dict[str, CityMatch] = {}
        for matched, score, idx in hits:
            city_id = self._fuzzy_city[idx]
            if score >= self.FUZZY_THRESHOLD and city_id not in best_by_city:
                best_by_city[city_id] = CityMatch(
                    city=self._cities[city_id], score=round(score, 1), matched_on=matched
                )
        ranked = sorted(best_by_city.values(), key=lambda m: m.score, reverse=True)[:limit]
        if not ranked:
            return CityResolution(query=query, best=None)
        ambiguous = len(ranked) > 1 and ranked[0].score - ranked[1].score < self.AMBIGUITY_MARGIN
        return CityResolution(
            query=query, best=ranked[0], alternatives=tuple(ranked[1:]), ambiguous=ambiguous
        )
