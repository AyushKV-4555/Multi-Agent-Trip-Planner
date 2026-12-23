"""Assemble the full synthetic dataset from reference data and a seed."""

import datetime as dt
import hashlib
import json
import random
from dataclasses import asdict, dataclass

from app.data.generator.hotels import EXTRA_HOTELS_PER_TIER, build_hotels
from app.data.generator.network import build_network, extend_network
from app.data.generator.reference import Reference, load_reference

# v3 = v2 rows unchanged + cities_added.json destinations + long-distance trains.
GENERATOR_VERSION = "3"


@dataclass
class Dataset:
    seed: int
    cities: list[dict]
    areas: list[dict]
    airlines: list[dict]
    airports: list[dict]
    stations: list[dict]
    gateways: list[dict]
    climate: list[dict]
    flights: list[dict]
    trains: list[dict]
    buses: list[dict]
    hotels: list[dict]
    room_types: list[dict]
    attractions: list[dict]

    def fingerprint(self) -> str:
        """Content hash: evals record it to prove two runs used identical data."""
        blob = json.dumps(asdict(self), sort_keys=True, default=str).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    def counts(self) -> dict[str, int]:
        return {k: len(v) for k, v in asdict(self).items() if isinstance(v, list)}


def build_dataset(seed: int, ref: Reference | None = None) -> Dataset:
    ref = ref or load_reference()
    rng = random.Random(seed)

    cities, areas, area_ids = [], [], {}
    for c in ref.cities:
        cities.append({
            "id": c.id, "name": c.name, "state": c.state, "lat": c.lat, "lon": c.lon,
            "tier": c.tier, "terrain": c.terrain.value, "tags": list(c.tags), "season": c.season,
            "cost_index": c.cost_index, "aliases": list(c.aliases),
            "airport_code": c.airport.code if c.airport else None,
            "station_code": c.station.code if c.station else None,
        })
        for a in c.areas:
            area_ids[(c.id, a.name)] = len(areas) + 1
            areas.append({"id": len(areas) + 1, "city_id": c.id, "name": a.name, "lat": a.lat,
                          "lon": a.lon, "tags": list(a.tags)})

    climate = [
        {"city_id": cid, **m} for cid, months in sorted(ref.climate.items()) for m in months
    ]
    city_ids = {c["id"] for c in cities}
    unknown = set(ref.attractions) - city_ids
    if unknown:
        raise ValueError(f"attractions.json references unknown cities {sorted(unknown)}")
    added = {c.id for c in ref.cities if c.added}
    # Original cities first (their ids are what v2 had), then the added ones.
    ordered = sorted(ref.attractions.items(), key=lambda kv: (kv[0] in added, kv[0]))
    attractions = []
    for city_id, items in ordered:
        for a in items:
            attractions.append({
                "id": len(attractions) + 1, "city_id": city_id, "name": a["name"],
                "lat": a["lat"], "lon": a["lon"], "category": a["category"],
                "indoor": bool(a["indoor"]), "duration_minutes": a["duration_min"],
                "opens": dt.time.fromisoformat(a["open"]), "closes": dt.time.fromisoformat(a["close"]),
                "closed_days": list(a["closed_days"]), "months": list(a.get("months") or []),
                "fee": a["fee"], "must_see": bool(a["must_see"]), "best_time": a["best_time"],
            })
    base = ref.base()
    net = build_network(rng, base)
    hotels, rooms = build_hotels(rng, base, area_ids)
    # Extension pass with its own stream, so the rows above stay exactly as in v2.
    ext = random.Random(f"extension-{seed}")
    net = extend_network(ext, ref, net)
    new_cities = Reference(tuple(c for c in ref.cities if c.added), ref.airports, ref.stations, {})
    more_hotels, more_rooms = build_hotels(ext, new_cities, area_ids, hotel_id=len(hotels) + 1,
                                           room_id=len(rooms) + 1)
    hotels += more_hotels
    rooms += more_rooms
    taken: dict[str, list[str]] = {}
    for h in hotels:
        taken.setdefault(h["city_id"], []).append(h["name"])
    counts = {c.id: EXTRA_HOTELS_PER_TIER.get(c.tier, 0) for c in ref.cities}
    more_hotels, more_rooms = build_hotels(ext, ref, area_ids, hotel_id=len(hotels) + 1,
                                           room_id=len(rooms) + 1, counts=counts, taken=taken)
    hotels += more_hotels
    rooms += more_rooms
    return Dataset(
        seed=seed, cities=cities, areas=areas, airlines=net.airlines, airports=net.airports,
        stations=net.stations, gateways=net.gateways, climate=climate, flights=net.flights,
        trains=net.trains, buses=net.buses, hotels=hotels, room_types=rooms,
        attractions=attractions,
    )
