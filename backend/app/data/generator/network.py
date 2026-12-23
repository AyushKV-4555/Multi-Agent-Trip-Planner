"""Generate the transport network: gateways, flight schedules, trains and bus routes.

Rules are tuned for realism, not completeness: hubs connect to almost everything, small
airports only to a few hubs (some seasonally), hill towns have no airport or railway and
are reached by road from a nearby gateway. That shape is what makes the planner's job
interesting (connections, mode switches, seasonal gaps).
"""

import datetime as dt
import itertools
import random
from dataclasses import dataclass

from app.data.generator.reference import RefAirport, RefCity, Reference, RefStation
from app.domain.geo import AirportSize, Terrain
from app.services.geo import drive_minutes, haversine_km, road_km

ALL_DAYS = [0, 1, 2, 3, 4, 5, 6]
ALL_MONTHS = list(range(1, 13))

AIRLINES = [
    # code, name, full_service, fare_factor, cabin kg, check-in kg, network weight
    ("IJ", "IndiJet", False, 1.0, 7, 15, 5),
    ("SK", "SkyLark", False, 0.95, 7, 15, 3),
    ("MN", "Monsoon Air", False, 0.9, 7, 15, 2),
    ("BH", "Bharat Air", True, 1.3, 7, 25, 3),
    ("SF", "Saffron Airways", True, 1.22, 7, 20, 2),
]
LCC = [a for a in AIRLINES if not a[2]]

# Small airports get hand-picked partners (as in reality: a handful of routes each).
SMALL_AIRPORT_ROUTES: dict[str, list[str]] = {
    "UDR": ["DEL", "BOM", "HYD", "BLR"],
    "JDH": ["DEL", "BOM", "BLR"],
    "JSA": ["DEL", "BOM"],
    "AGR": ["BOM", "BLR"],
    "IXL": ["DEL", "BOM", "SXR"],
    "DED": ["DEL", "BOM", "BLR", "HYD"],
    "IXM": ["MAA", "BLR", "BOM", "HYD", "DEL"],
    "IXE": ["BOM", "BLR", "DEL", "HYD"],
    "IXZ": ["MAA", "CCU", "DEL", "BLR"],
    "MYQ": ["MAA", "HYD"],
    "SLV": ["DEL"],
    "KUU": ["DEL", "IXC"],
    "VDY": ["BLR", "HYD"],
}
# Seasonal airports: flights only in these months.
SEASONAL_AIRPORTS: dict[str, list[int]] = {
    "JSA": [10, 11, 12, 1, 2, 3],
    "KUU": [3, 4, 5, 6, 7, 8, 9, 10, 11],
}

MAJOR_STATIONS = {"NDLS", "CSMT", "SBC", "MAS", "HWH", "SC"}
BIG_STATIONS = MAJOR_STATIONS | {"PUNE", "ADI", "JP", "LKO", "ERS", "BBS", "GHY", "BSB", "CDG",
                                 "NJP", "TVC", "CBE", "MAO", "VSKP", "INDB"}
# Stations that only have hand-written services.
EXPLICIT_ONLY_STATIONS = {"KLK", "MTP", "SML"}

# name, typical rating, fare factor, regions served (None = nationwide)
BUS_OPERATORS = [
    ("State Roadways", 3.4, 0.85, None),
    ("GreenLine Coaches", 4.3, 1.05, None),
    ("NightOwl Sleeper Lines", 4.1, 1.0, None),
    ("RoadStar Travels", 3.9, 0.95, None),
    ("Deccan Voyager", 4.2, 1.05, {"south", "west"}),
    ("Northern Roadlines", 4.0, 1.0, {"north"}),
    ("Coastal Cruiser", 4.1, 1.0, {"south", "west"}),
    ("Himalayan Roadways", 4.0, 1.05, {"north"}),
    ("Eastern Express Travels", 3.9, 0.95, {"east", "northeast"}),
]
STATE_REGION = {
    "Delhi": "north", "Chandigarh": "north", "Punjab": "north", "Himachal Pradesh": "north",
    "Uttarakhand": "north", "Uttar Pradesh": "north", "Rajasthan": "north",
    "Jammu and Kashmir": "north", "Ladakh": "north",
    "Maharashtra": "west", "Gujarat": "west", "Goa": "west", "Madhya Pradesh": "west",
    "Karnataka": "south", "Kerala": "south", "Tamil Nadu": "south", "Telangana": "south",
    "Andhra Pradesh": "south", "Puducherry": "south",
    "West Bengal": "east", "Odisha": "east", "Assam": "northeast", "Sikkim": "northeast",
    "Andaman and Nicobar Islands": "east", "Meghalaya": "northeast",
}
BUS_FARE_PER_KM = {"non_ac_seater": 1.1, "non_ac_sleeper": 1.5, "ac_seater": 1.6,
                   "volvo_ac": 2.1, "ac_sleeper": 2.4}
BUS_SEATS = {"non_ac_seater": 45, "non_ac_sleeper": 36, "ac_seater": 41,
             "volvo_ac": 49, "ac_sleeper": 36}

TRAIN_SPEED = {"vande_bharat": 78, "shatabdi": 72, "rajdhani": 72, "superfast": 60,
               "express": 50, "toy_train": 18}
TRAIN_TYPE_FARE_MULT = {"vande_bharat": 1.3, "shatabdi": 1.15, "rajdhani": 1.25,
                        "superfast": 1.05, "express": 1.0, "toy_train": 1.0}
# class -> (base, per km, capacity)
TRAIN_CLASS_FARE = {"SL": (60, 0.55, 480), "3A": (140, 1.45, 300), "2A": (200, 2.05, 110),
                    "1A": (320, 3.4, 20), "CC": (100, 1.35, 480), "EC": (200, 2.7, 52)}
TRAIN_CLASSES = {
    "vande_bharat": ["CC", "EC"], "shatabdi": ["CC", "EC"], "rajdhani": ["3A", "2A", "1A"],
    "superfast": ["SL", "3A", "2A", "1A"], "express": ["SL", "3A", "2A"], "toy_train": ["CC", "EC"],
}
TRAIN_NO_START = {"shatabdi": 12001, "rajdhani": 12301, "superfast": 12601, "vande_bharat": 22401,
                  "express": 15001, "toy_train": 52451}


@dataclass
class NetworkData:
    airlines: list[dict]
    airports: list[dict]
    stations: list[dict]
    gateways: list[dict]
    flights: list[dict]
    trains: list[dict]
    buses: list[dict]


def _round5(minutes: float) -> int:
    return int(round(minutes / 5) * 5)


def _time(minutes_from_midnight: int) -> dt.time:
    m = minutes_from_midnight % (24 * 60)
    return dt.time(m // 60, m % 60)


def _dist(a, b) -> float:
    return haversine_km(a.lat, a.lon, b.lat, b.lon)


def _pick_days(rng: random.Random, n: int) -> list[int]:
    return sorted(rng.sample(ALL_DAYS, n)) if n < 7 else ALL_DAYS


# --------------------------------------------------------------------------- gateways


def build_gateways(ref: Reference, only: set[str] | None = None) -> list[dict]:
    """Own airport/station plus nearby ones reachable by road (for towns without them)."""
    rows: list[dict] = []
    terrain_of = {c.id: c.terrain for c in ref.cities}
    for city in ref.cities:
        if only is not None and city.id not in only:
            continue
        if city.terrain is Terrain.ISLAND:
            candidates_ap = [city.airport] if city.airport else []
            candidates_st: list[RefStation] = []
        else:
            candidates_ap = list(ref.airports)
            candidates_st = list(ref.stations)
        for kind, items, max_km, keep in (("airport", candidates_ap, 330, 3),
                                          ("station", candidates_st, 260, 3)):
            scored = []
            for g in items:
                own = g.city_id == city.id
                straight = _dist(city, g)
                rk = max(1, road_km(straight, city.terrain))
                if own or rk <= max_km:
                    scored.append((not own, rk, g, own))
            scored.sort(key=lambda s: (s[0], s[1]))
            for _, rk, g, own in scored[:keep]:
                # Standalone gateways (Bagdogra, Kalka...) sit in the plains below the hills.
                g_terrain = terrain_of.get(g.city_id, Terrain.PLAIN) if g.city_id else Terrain.PLAIN
                rows.append({"city_id": city.id, "kind": kind, "code": g.code, "road_km": rk,
                             "drive_minutes": drive_minutes(rk, city.terrain, g_terrain),
                             "is_own": own})
    return rows


# ---------------------------------------------------------------------------- flights


def _flight_frequency(rng: random.Random, a: RefAirport, b: RefAirport, km: float) -> int:
    sizes = {a.size, b.size}
    if km < 250:
        return 0
    if sizes == {AirportSize.HUB}:
        return rng.randint(6, 9)
    if AirportSize.HUB in sizes and AirportSize.LARGE in sizes:
        return rng.randint(3, 6)
    if AirportSize.HUB in sizes and AirportSize.MEDIUM in sizes:
        return rng.randint(2, 4)
    if sizes == {AirportSize.LARGE}:
        return rng.randint(1, 2) if rng.random() < 0.75 else 0
    if sizes == {AirportSize.LARGE, AirportSize.MEDIUM}:
        return 1 if km > 400 and rng.random() < 0.4 else 0
    if sizes == {AirportSize.MEDIUM}:
        return 1 if km > 500 and rng.random() < 0.15 else 0
    return 0


def build_flights(rng: random.Random, ref: Reference) -> list[dict]:
    by_code = {a.code: a for a in ref.airports}
    pairs: dict[tuple[str, str], int] = {}

    for a, b in itertools.combinations(ref.airports, 2):
        if AirportSize.SMALL in (a.size, b.size):
            continue
        f = _flight_frequency(rng, a, b, _dist(a, b))
        if f:
            pairs[tuple(sorted((a.code, b.code)))] = f
    for small, partners in SMALL_AIRPORT_ROUTES.items():
        for p in partners:
            hub = by_code[p].size is AirportSize.HUB
            pairs[tuple(sorted((small, p)))] = rng.randint(1, 2) if hub else 1

    counters = {code: rng.randint(1, 4) * 100 + 1 for code, *_ in AIRLINES}
    return _flight_rows(rng, by_code, pairs, counters)


def _flight_rows(rng: random.Random, by_code: dict[str, RefAirport],
                 pairs: dict[tuple[str, str], int], counters: dict[str, int]) -> list[dict]:
    flights: list[dict] = []
    for (x, y), freq in sorted(pairs.items()):
        for origin, dest in ((x, y), (y, x)):
            a, b = by_code[origin], by_code[dest]
            km = _dist(a, b)
            small_route = AirportSize.SMALL in (a.size, b.size)
            pool = LCC if small_route else AIRLINES
            weights = [w for *_, w in pool]
            months = SEASONAL_AIRPORTS.get(origin) or SEASONAL_AIRPORTS.get(dest) or ALL_MONTHS
            # Spread departures through the day: one random time per slot.
            slot = (22 * 60 - 5 * 60) // freq
            for i in range(freq):
                code, _, full, factor, *_ = rng.choices(pool, weights=weights)[0]
                dep = 5 * 60 + i * slot + rng.randint(0, max(slot - 30, 0))
                dep = _round5(dep)
                days = ALL_DAYS if not small_route or rng.random() < 0.4 else _pick_days(
                    rng, rng.randint(3, 6))
                base = (1500 + 4.0 * km) * factor * (1.15 if small_route else 1.0)
                flights.append({
                    "flight_no": f"{code}{counters[code]}",
                    "airline_code": code,
                    "origin": origin,
                    "destination": dest,
                    "departure_time": _time(dep),
                    "duration_minutes": _round5(30 + 0.075 * km + rng.randint(-5, 10)),
                    "distance_km": round(km),
                    "days_of_week": days,
                    "operating_months": months,
                    "seats": 78 if small_route else (168 if full else 186),
                    "base_fare": int(round(base, -1)),
                })
                counters[code] += rng.randint(1, 7)
    return flights


# ----------------------------------------------------------------------------- trains


def _train_row(rng, no: int, ttype: str, o: RefStation, d: RefStation, names: dict[str, str],
               rail_km: float, dep_min: int, days: list[int]) -> dict:
    duration = _round5(rail_km / TRAIN_SPEED[ttype] * 60 + rng.randint(0, 25))
    classes = {}
    for cls in TRAIN_CLASSES[ttype]:
        if cls == "1A" and ttype == "superfast" and rng.random() > 0.35:
            continue
        base, per_km, cap = TRAIN_CLASS_FARE[cls]
        fare = (base + per_km * rail_km) * TRAIN_TYPE_FARE_MULT[ttype]
        classes[cls] = {"fare": int(round(fare, -1)), "capacity": cap}
    label = {
        "vande_bharat": f"{names[o.code]} - {names[d.code]} Vande Bharat",
        "shatabdi": f"{names[o.code]} {names[d.code]} Shatabdi",
        "rajdhani": f"{names[d.code]} Rajdhani",
        "superfast": f"{names[o.code]} {names[d.code]} Superfast Express",
        "express": f"{names[o.code]} {names[d.code]} Express",
        "toy_train": f"{names[o.code]} {names[d.code]} Heritage Toy Train",
    }[ttype]
    return {"train_no": str(no), "name": label, "train_type": ttype, "origin": o.code,
            "destination": d.code, "departure_time": _time(_round5(dep_min)),
            "duration_minutes": duration, "distance_km": round(rail_km), "days_of_week": days,
            "classes": classes}


def _departure_for(rng: random.Random, ttype: str, rail_km: float) -> int:
    if ttype in ("vande_bharat", "shatabdi"):
        return rng.choice([rng.randint(330, 480), rng.randint(840, 960)])
    hours = rail_km / TRAIN_SPEED[ttype]
    if 7 <= hours <= 18:
        # Overnight: aim to arrive between 05:30 and 09:30.
        arrive = rng.randint(330, 570)
        return int(arrive - hours * 60) % (24 * 60)
    return rng.randint(300, 1350)


class _Trains:
    """Adds trains in both directions, numbering each type's services in sequence."""

    def __init__(self, rng: random.Random, ref: Reference, next_no: dict[str, int]) -> None:
        city_name = {c.id: c.name for c in ref.cities}
        self.names = {s.code: city_name.get(s.city_id, s.name) if s.city_id else s.name
                      for s in ref.stations}
        self.rng, self.next_no, self.rows = rng, next_no, []

    def add_pair(self, ttype: str, a: RefStation, b: RefStation, rail_km: float,
                 days: list[int] | None = None) -> None:
        rng = self.rng
        no = self.next_no[ttype]
        self.next_no[ttype] += 2
        d = days or ALL_DAYS
        self.rows.append(_train_row(rng, no, ttype, a, b, self.names, rail_km,
                                    _departure_for(rng, ttype, rail_km), d))
        self.rows.append(_train_row(rng, no + 1, ttype, b, a, self.names, rail_km,
                                    _departure_for(rng, ttype, rail_km), d))

    def pair(self, a: RefStation, b: RefStation) -> None:
        """The regular network rule for one station pair."""
        rng, add_pair = self.rng, self.add_pair
        if a.code in EXPLICIT_ONLY_STATIONS or b.code in EXPLICIT_ONLY_STATIONS:
            return
        rail_km = _dist(a, b) * 1.25
        if rail_km < 120 or rail_km > 2800:
            return
        both_major = a.code in MAJOR_STATIONS and b.code in MAJOR_STATIONS
        one_major = (a.code in MAJOR_STATIONS) != (b.code in MAJOR_STATIONS)
        both_big = a.code in BIG_STATIONS and b.code in BIG_STATIONS

        if both_major:
            count = rng.randint(3, 5)
        elif one_major and rail_km <= 2300:
            count = rng.randint(1, 3)
        elif rail_km <= 1400 and rng.random() < (0.6 if rail_km < 600 else 0.28):
            count = rng.randint(1, 2)
        else:
            return

        types: list[str] = []
        if both_big and rail_km <= 750:
            types.append(rng.choice(["vande_bharat", "shatabdi"]))
        if both_big and rail_km > 900 and (both_major or one_major):
            types.append("rajdhani")
        while len(types) < count:
            types.append("superfast" if rng.random() < 0.55 else "express")
        for i, ttype in enumerate(types[:max(count, len(types))]):
            daily = i == 0 or both_major or rng.random() < 0.4
            add_pair(ttype, a, b, rail_km, None if daily else _pick_days(rng, rng.randint(2, 5)))


def build_trains(rng: random.Random, ref: Reference) -> list[dict]:
    st = {s.code: s for s in ref.stations}
    t = _Trains(rng, ref, dict(TRAIN_NO_START))
    for a, b in itertools.combinations(ref.stations, 2):
        t.pair(a, b)
    # Hand-written services for hill railways and their feeder stations.
    t.add_pair("shatabdi", st["NDLS"], st["KLK"], 300)
    t.add_pair("superfast", st["NDLS"], st["KLK"], 300)
    t.add_pair("toy_train", st["KLK"], st["SML"], 96)
    t.add_pair("toy_train", st["KLK"], st["SML"], 96)
    t.add_pair("superfast", st["MAS"], st["MTP"], 530)
    return t.rows


# ------------------------------------------------------------------------------ buses


def _central_area(city: RefCity) -> str:
    for tag in ("near_station", "central"):
        for a in city.areas:
            if tag in a.tags:
                return a.name
    return city.areas[0].name


def build_buses(rng: random.Random, ref: Reference) -> list[dict]:
    cities = [c for c in ref.cities if c.terrain is not Terrain.ISLAND]
    no_rail_air = {c.id for c in cities if c.airport is None and c.station is None}
    by_id = {c.id: c for c in cities}
    pairs = _bus_pairs(rng, cities, no_rail_air, itertools.combinations(cities, 2))
    _road_only_links(rng, pairs, cities, no_rail_air, sorted(no_rail_air))
    for key in SEASONAL_BUSES:
        pairs[key] = 2
    return _bus_rows(rng, pairs, by_id, 1)


SEASONAL_BUSES = {("leh", "manali"): [6, 7, 8, 9], ("leh", "srinagar"): [5, 6, 7, 8, 9, 10]}


def _bus_pairs(rng: random.Random, cities: list[RefCity], no_rail_air: set[str],
               combos) -> dict[tuple[str, str], int]:
    pairs: dict[tuple[str, str], int] = {}
    for a, b in combos:
        if "leh" in (a.id, b.id):
            continue  # Leh is reachable by road only via the two seasonal highways
        rk = road_km(_dist(a, b), a.terrain, b.terrain)
        if rk < 80 or rk > 750:
            continue
        touristy = bool({a.id, b.id} & no_rail_air) or "metro" in (a.tier, b.tier)
        p = 0.85 if rk <= 400 else (0.55 if touristy else 0.3)
        if rng.random() < p:
            busy = "metro" in (a.tier, b.tier) and bool({a.id, b.id} & no_rail_air)
            pairs[(a.id, b.id)] = rng.randint(3, 4) if busy else rng.randint(1, 4)
    return pairs


def _road_only_links(rng: random.Random, pairs: dict[tuple[str, str], int], cities: list[RefCity],
                     no_rail_air: set[str], towns: list[str]) -> None:
    """Every road-only town gets buses to its three nearest non-road-only cities."""
    by_id = {c.id: c for c in cities}
    for cid in towns:
        c = by_id[cid]
        others = sorted((road_km(_dist(c, o), c.terrain, o.terrain), o.id) for o in cities
                        if o.id != cid and o.id not in no_rail_air and o.id != "leh")
        for rk, oid in others[:3]:
            if rk <= 750:
                pairs.setdefault(tuple(sorted((cid, oid))), rng.randint(2, 4))


def _bus_rows(rng: random.Random, pairs: dict[tuple[str, str], int], by_id: dict[str, RefCity],
              route_id: int) -> list[dict]:
    seasonal = SEASONAL_BUSES
    buses: list[dict] = []
    for (x, y), n_ops in sorted(pairs.items()):
        months = seasonal.get((x, y)) or seasonal.get((y, x)) or ALL_MONTHS
        for o_id, d_id in ((x, y), (y, x)):
            o, d = by_id[o_id], by_id[d_id]
            rk = road_km(_dist(o, d), o.terrain, d.terrain)
            if (x, y) in seasonal:
                rk = {"manali": 430, "srinagar": 420}[x if x != "leh" else y]
            minutes = _round5(drive_minutes(rk, o.terrain, d.terrain) + 20)
            overnight = minutes > 7 * 60
            regions = {STATE_REGION[o.state], STATE_REGION[d.state]}
            operators = [op for op in BUS_OPERATORS if op[3] is None or op[3] & regions]
            for op_name, op_rating, op_factor, _ in rng.sample(operators, min(n_ops, len(operators))):
                if overnight:
                    btype = rng.choice(["ac_sleeper", "ac_sleeper", "non_ac_sleeper", "volvo_ac"])
                    dep = rng.randint(18 * 60, 23 * 60)
                else:
                    btype = rng.choice(["ac_seater", "volvo_ac", "non_ac_seater"])
                    dep = rng.randint(6 * 60, 15 * 60)
                if op_name == "State Roadways":
                    btype = "non_ac_sleeper" if overnight else "non_ac_seater"
                fare = (50 + BUS_FARE_PER_KM[btype] * rk) * op_factor
                buses.append({
                    "id": route_id, "operator": op_name, "bus_type": btype,
                    "origin_city": o_id, "destination_city": d_id,
                    "boarding_point": _central_area(o), "dropping_point": _central_area(d),
                    "departure_time": _time(_round5(dep)), "duration_minutes": minutes,
                    "distance_km": rk, "days_of_week": ALL_DAYS, "operating_months": months,
                    "seats": BUS_SEATS[btype], "base_fare": int(round(fare, -1)),
                    "rating": round(min(4.8, max(3.0, op_rating + rng.uniform(-0.3, 0.3))), 1),
                })
                route_id += 1
    return buses


# ------------------------------------------------------------------------- extension

# Long-distance expresses (Delhi-Kerala, Kolkata-Kanyakumari...): a major terminal to any
# station up to this rail distance gets at least one train, often not daily (as in reality).
LONG_DISTANCE_KM = 3700


def _long_distance(t: _Trains, rng: random.Random, stations: list[RefStation],
                   served: set[frozenset[str]]) -> None:
    for a, b in itertools.combinations(stations, 2):
        if a.code in EXPLICIT_ONLY_STATIONS or b.code in EXPLICIT_ONLY_STATIONS:
            continue
        if (a.code in MAJOR_STATIONS) == (b.code in MAJOR_STATIONS):
            continue  # exactly one major terminal
        if frozenset((a.code, b.code)) in served:
            continue
        rail_km = _dist(a, b) * 1.25
        if rail_km < 2300 or rail_km > LONG_DISTANCE_KM:
            continue
        both_big = a.code in BIG_STATIONS and b.code in BIG_STATIONS
        ttype = "rajdhani" if both_big and rng.random() < 0.5 else (
            "superfast" if rng.random() < 0.6 else "express")
        days = None if rng.random() < 0.35 else _pick_days(rng, rng.randint(2, 4))
        t.add_pair(ttype, a, b, rail_km, days)
        served.add(frozenset((a.code, b.code)))


def extend_network(rng: random.Random, ref: Reference, net: NetworkData) -> NetworkData:
    """Add cities_added.json destinations and long-distance trains to a v2 network.

    Runs after the original generation with its own random stream, so every original row is
    unchanged; new rows get ids and numbers after the existing ones.
    """
    new_cities = {c.id for c in ref.cities if c.added}
    new_ap = [a for a in ref.airports if a.added]
    new_st = [s for s in ref.stations if s.added]
    net.airports += [{"code": a.code, "name": a.name, "city_id": a.city_id, "lat": a.lat,
                      "lon": a.lon, "size": a.size.value} for a in new_ap]
    net.stations += [{"code": s.code, "name": s.name, "city_id": s.city_id, "lat": s.lat,
                      "lon": s.lon} for s in new_st]
    net.gateways += build_gateways(ref, only=new_cities)

    # Flights: small airports to their hand-picked partners, others by the usual frequencies.
    by_code = {a.code: a for a in ref.airports}
    pairs: dict[tuple[str, str], int] = {}
    old_ap = [a for a in ref.airports if not a.added]
    for a in new_ap:
        if a.size is AirportSize.SMALL:
            for p in ref.small_airport_routes.get(a.code, []):
                hub = by_code[p].size is AirportSize.HUB
                pairs[tuple(sorted((a.code, p)))] = rng.randint(1, 2) if hub else 1
            continue
        for b in old_ap + new_ap:
            if b.code == a.code or b.size is AirportSize.SMALL:
                continue
            f = _flight_frequency(rng, a, b, _dist(a, b))
            if f:
                pairs[tuple(sorted((a.code, b.code)))] = f
    counters: dict[str, int] = {}
    for f in net.flights:
        code = f["airline_code"]
        counters[code] = max(counters.get(code, 0), int(f["flight_no"][len(code):]) + 3)
    net.flights += _flight_rows(rng, by_code, pairs, counters)

    # Trains: new stations follow the regular rules; then the long-distance pass for all.
    next_no = dict(TRAIN_NO_START)
    for row in net.trains:
        ttype = row["train_type"]
        next_no[ttype] = max(next_no[ttype], int(row["train_no"]) + 1 + int(row["train_no"]) % 2)
    t = _Trains(rng, ref, next_no)
    old_st = [s for s in ref.stations if not s.added]
    for a in new_st:
        for b in old_st:
            t.pair(a, b)
    for a, b in itertools.combinations(new_st, 2):
        t.pair(a, b)
    served = {frozenset((r["origin"], r["destination"])) for r in net.trains + t.rows}
    _long_distance(t, rng, list(ref.stations), served)
    net.trains += t.rows

    # Buses: pairs that involve a new city, plus links for new road-only towns.
    cities = [c for c in ref.cities if c.terrain is not Terrain.ISLAND]
    no_rail_air = {c.id for c in cities if c.airport is None and c.station is None}
    combos = [(a, b) for a, b in itertools.combinations(cities, 2)
              if a.id in new_cities or b.id in new_cities]
    bus_pairs = _bus_pairs(rng, cities, no_rail_air, combos)
    _road_only_links(rng, bus_pairs, cities, no_rail_air, sorted(no_rail_air & new_cities))
    existing = {(b["origin_city"], b["destination_city"]) for b in net.buses}
    bus_pairs = {k: v for k, v in bus_pairs.items() if k not in existing}
    next_id = max((b["id"] for b in net.buses), default=0) + 1
    net.buses += _bus_rows(rng, bus_pairs, {c.id: c for c in cities}, next_id)
    return net


# ------------------------------------------------------------------------------- all


def build_network(rng: random.Random, ref: Reference) -> NetworkData:
    airlines = [{"code": c, "name": n, "full_service": f, "fare_factor": ff,
                 "cabin_baggage_kg": cb, "checkin_baggage_kg": ck}
                for c, n, f, ff, cb, ck, _ in AIRLINES]
    airports = [{"code": a.code, "name": a.name, "city_id": a.city_id, "lat": a.lat,
                 "lon": a.lon, "size": a.size.value} for a in ref.airports]
    stations = [{"code": s.code, "name": s.name, "city_id": s.city_id, "lat": s.lat,
                 "lon": s.lon} for s in ref.stations]
    return NetworkData(
        airlines=airlines, airports=airports, stations=stations,
        gateways=build_gateways(ref),
        flights=build_flights(rng, ref),
        trains=build_trains(rng, ref),
        buses=build_buses(rng, ref),
    )
