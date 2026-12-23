"""Load the hand-curated reference files (cities, areas, airports, stations, climate)."""

import json
from dataclasses import dataclass, field
from functools import lru_cache
from importlib import resources

from app.domain.geo import AirportSize, Terrain


@dataclass(frozen=True)
class RefArea:
    name: str
    lat: float
    lon: float
    tags: tuple[str, ...]


@dataclass(frozen=True)
class RefAirport:
    code: str
    name: str
    lat: float
    lon: float
    size: AirportSize
    city_id: str | None = None
    added: bool = False  # from cities_added.json (generated in the extension pass)


@dataclass(frozen=True)
class RefStation:
    code: str
    name: str
    lat: float
    lon: float
    city_id: str | None = None
    added: bool = False


@dataclass(frozen=True)
class RefCity:
    id: str
    name: str
    state: str
    lat: float
    lon: float
    tier: str
    terrain: Terrain
    tags: tuple[str, ...]
    season: str
    cost_index: float
    aliases: tuple[str, ...]
    airport: RefAirport | None
    station: RefStation | None
    areas: tuple[RefArea, ...] = field(default_factory=tuple)
    added: bool = False


@dataclass(frozen=True)
class Reference:
    cities: tuple[RefCity, ...]
    airports: tuple[RefAirport, ...]  # city airports + standalone
    stations: tuple[RefStation, ...]
    climate: dict[str, list[dict]]  # city_id -> 12 monthly records (may be empty)
    attractions: dict[str, list[dict]] = field(default_factory=dict)
    small_airport_routes: dict[str, list[str]] = field(default_factory=dict)  # added airports

    def base(self) -> "Reference":
        """The original reference (without cities_added.json): what generator v2 was built on."""
        return Reference(tuple(c for c in self.cities if not c.added),
                         tuple(a for a in self.airports if not a.added),
                         tuple(s for s in self.stations if not s.added),
                         self.climate, self.attractions)


def _read_json(name: str) -> dict:
    path = resources.files("app.data.reference").joinpath(name)
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache
def load_reference() -> Reference:
    cities: list[RefCity] = []
    airports: list[RefAirport] = []
    stations: list[RefStation] = []
    # Base cities first, then the added ones: appending keeps area and attraction ids stable.
    for file, added in (("cities.json", False), ("cities_added.json", True)):
        raw = _read_json(file)
        city_airports, city_stations = [], []
        for c in raw.get("cities", []):
            ap = st = None
            if c.get("airport"):
                a = c["airport"]
                ap = RefAirport(a["code"], a["name"], a["lat"], a["lon"], AirportSize(a["size"]),
                                c["id"], added)
                city_airports.append(ap)
            if c.get("station"):
                s = c["station"]
                st = RefStation(s["code"], s["name"], s["lat"], s["lon"], c["id"], added)
                city_stations.append(st)
            cities.append(RefCity(
                id=c["id"], name=c["name"], state=c["state"], lat=c["lat"], lon=c["lon"],
                tier=c["tier"], terrain=Terrain(c["terrain"]), tags=tuple(c["tags"]),
                season=c["season"], cost_index=c["cost_index"], aliases=tuple(c["aliases"]),
                airport=ap, station=st,
                areas=tuple(RefArea(a["name"], a["lat"], a["lon"], tuple(a["tags"]))
                            for a in c["areas"]),
                added=added,
            ))
        airports += city_airports + [
            RefAirport(a["code"], a["name"], a["lat"], a["lon"], AirportSize(a["size"]), None, added)
            for a in raw.get("standalone_airports", [])]
        stations += city_stations + [RefStation(s["code"], s["name"], s["lat"], s["lon"], None, added)
                                     for s in raw.get("standalone_stations", [])]
    small_routes = _read_json("cities_added.json").get("small_airport_routes", {})

    climate = _read_json("climate_normals.json").get("cities", {})
    raw_attr = _read_json("attractions.json")
    columns = raw_attr.get("_columns", [])
    attractions = {
        city_id: [dict(zip(columns, row, strict=False)) for row in rows]
        for city_id, rows in raw_attr.get("cities", {}).items()
    }
    return Reference(tuple(cities), tuple(airports), tuple(stations), climate, attractions,
                     small_routes)
