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


@dataclass(frozen=True)
class RefStation:
    code: str
    name: str
    lat: float
    lon: float
    city_id: str | None = None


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


@dataclass(frozen=True)
class Reference:
    cities: tuple[RefCity, ...]
    airports: tuple[RefAirport, ...]  # city airports + standalone
    stations: tuple[RefStation, ...]
    climate: dict[str, list[dict]]  # city_id -> 12 monthly records (may be empty)
    attractions: dict[str, list[dict]] = field(default_factory=dict)


def _read_json(name: str) -> dict:
    path = resources.files("app.data.reference").joinpath(name)
    if not path.is_file():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


@lru_cache
def load_reference() -> Reference:
    raw = _read_json("cities.json")
    cities: list[RefCity] = []
    airports: list[RefAirport] = []
    stations: list[RefStation] = []

    for c in raw["cities"]:
        ap = st = None
        if c.get("airport"):
            a = c["airport"]
            ap = RefAirport(a["code"], a["name"], a["lat"], a["lon"], AirportSize(a["size"]), c["id"])
            airports.append(ap)
        if c.get("station"):
            s = c["station"]
            st = RefStation(s["code"], s["name"], s["lat"], s["lon"], c["id"])
            stations.append(st)
        cities.append(RefCity(
            id=c["id"], name=c["name"], state=c["state"], lat=c["lat"], lon=c["lon"],
            tier=c["tier"], terrain=Terrain(c["terrain"]), tags=tuple(c["tags"]),
            season=c["season"], cost_index=c["cost_index"], aliases=tuple(c["aliases"]),
            airport=ap, station=st,
            areas=tuple(RefArea(a["name"], a["lat"], a["lon"], tuple(a["tags"]))
                        for a in c["areas"]),
        ))

    for a in raw.get("standalone_airports", []):
        airports.append(RefAirport(a["code"], a["name"], a["lat"], a["lon"], AirportSize(a["size"])))
    for s in raw.get("standalone_stations", []):
        stations.append(RefStation(s["code"], s["name"], s["lat"], s["lon"]))

    climate = _read_json("climate_normals.json").get("cities", {})
    raw_attr = _read_json("attractions.json")
    columns = raw_attr.get("_columns", [])
    attractions = {
        city_id: [dict(zip(columns, row, strict=False)) for row in rows]
        for city_id, rows in raw_attr.get("cities", {}).items()
    }
    return Reference(tuple(cities), tuple(airports), tuple(stations), climate, attractions)
