"""Mock transport supplier: flights, trains and buses between any two supported cities.

Deterministic (the same route and date always give the same options) and rule-based, so the
results are believable and explainable:
- flights need an airport at both ends (or one within 150 km, with a road transfer) and 300+ km;
- trains need a station at both ends and at most a ~40 h journey;
- buses run up to ~1,100 km by road; nothing but flights reaches an island.
A real supplier would replace `search` and `mode_summary` without touching the graph.
"""

import datetime as dt
import random

from app.schemas import MODES, Mode, TransportOption
from app.services.cities import City, Point, distance_km, haversine_km

AIRLINES = [("IndiGo", "6E"), ("Air India", "AI"), ("Akasa Air", "QP"), ("SpiceJet", "SG"),
            ("Air India Express", "IX")]
BUS_OPERATORS = ["IntrCity SmartBus", "Zingbus", "VRL Travels", "State Transport", "NueGo"]
TRAIN_CLASSES = {"SL": ("Sleeper (SL)", 0.6), "3A": ("AC 3 Tier (3A)", 1.6),
                 "2A": ("AC 2 Tier (2A)", 2.3), "CC": ("AC Chair Car (CC)", 1.45)}
MAX_TRAIN_HOURS = 45
BUS_CLASSES = [("AC Sleeper", 2.3), ("Volvo AC Seater", 1.9), ("Non-AC Seater", 1.1)]


def rail_km(a: City, b: City) -> float:
    return distance_km(a, b) * 1.25


def train_speed(km: float) -> float:
    return 55 if km < 800 else 65  # long-distance expresses average more


def road_km(a: City, b: City) -> float:
    winding = 1.5 if "hill" in (a.terrain, b.terrain) or "mountain" in (a.terrain, b.terrain) else 1.25
    return distance_km(a, b) * winding


def _transfer(city: City, point: Point) -> str | None:
    km = haversine_km(city.lat, city.lon, point.lat, point.lon)
    if km < 25:
        return None
    hours = km * 1.4 / 40
    return f"{point.name} is about {km * 1.3:.0f} km from {city.name}: roughly {hours:.1f} h by road."


def unavailable_reason(mode: Mode, a: City, b: City) -> str | None:
    """Why `mode` can't connect the two cities, or None if it can."""
    if mode == "flight":
        if not a.airport or not b.airport:
            missing = a if not a.airport else b
            return f"No airport near {missing.name}"
        if a.airport.code == b.airport.code or distance_km(a, b) < 300:
            return "Too close to fly"
    elif mode == "train":
        if a.island or b.island:
            return "No rail link to the islands"
        if not a.station or not b.station:
            missing = a if not a.station else b
            return f"No railway station near {missing.name}"
        if a.station.code == b.station.code:
            return "Same station"
        if rail_km(a, b) / train_speed(rail_km(a, b)) > MAX_TRAIN_HOURS:
            return "Too far by train"
    else:
        if a.island or b.island:
            return "No road link to the islands"
        if road_km(a, b) > 1100:
            return "Too far by bus"
    return None


def _round5(minutes: float) -> int:
    return int(round(minutes / 5) * 5)


def _price_factor(date: dt.date, rng: random.Random) -> float:
    weekend = 1.12 if date.weekday() in (4, 6) else 1.0
    peak = 1.15 if (date.month == 12 and date.day >= 20) or (date.month == 1 and date.day <= 2) else 1.0
    return weekend * peak * rng.uniform(0.85, 1.25)


def _departures(rng: random.Random, n: int, first: int, last: int) -> list[int]:
    """n distinct departure times (minutes after midnight) between first and last hour."""
    slots = sorted(rng.sample(range(first * 12, last * 12), n))
    return [s * 5 for s in slots]


def search(mode: Mode, a: City, b: City, date: dt.date, direction: str = "outbound") -> list[TransportOption]:
    """Options from a to b on date, sorted by departure. Empty if the mode can't connect them."""
    if unavailable_reason(mode, a, b):
        return []
    rng = random.Random(f"{mode}:{a.id}:{b.id}:{date.isoformat()}")
    factor = _price_factor(date, rng)
    day0 = dt.datetime.combine(date, dt.time(0, 0))
    options: list[TransportOption] = []

    def add(operator: str, number: str, cls: str, start_min: int, duration: int, price: float,
            src: str, dst: str, note: str | None) -> None:
        depart = day0 + dt.timedelta(minutes=start_min)
        options.append(TransportOption(
            id=f"{mode[0]}{direction[0]}{len(options) + 1}", mode=mode, direction=direction,
            operator=operator, number=number, travel_class=cls, from_city=a.id, to_city=b.id,
            from_point=src, to_point=dst, depart=depart, arrive=depart + dt.timedelta(minutes=duration),
            duration_min=duration, price=int(round(price * factor / 10) * 10), transfer_note=note))

    if mode == "flight":
        km = haversine_km(a.airport.lat, a.airport.lon, b.airport.lat, b.airport.lon)
        base = 50 + km / 12
        notes = [n for n in (_transfer(a, a.airport), _transfer(b, b.airport)) if n]
        for start in _departures(rng, 5, 6, 22):
            airline, code = rng.choice(AIRLINES)
            add(airline, f"{code} {rng.randint(200, 6999)}", "Economy", start,
                _round5(base * rng.uniform(1.0, 1.12)), 1800 + km * 3.6 * rng.uniform(0.9, 1.3),
                a.airport.name, b.airport.name, " ".join(notes) or None)

    elif mode == "train":
        km = rail_km(a, b)
        hours = km / train_speed(km) * rng.uniform(0.9, 1.05)
        notes = [n for n in (_transfer(a, a.station), _transfer(b, b.station)) if n]
        names = [f"{b.name} Superfast Express", f"{a.name}–{b.name} Express", f"{b.name} Mail"]
        if km < 750:
            names.insert(0, "Vande Bharat Express")
        elif a.tier in ("metro", "large") and b.tier in ("metro", "large"):
            names.insert(0, "Rajdhani Express")
        for name, start in zip(names, _departures(rng, len(names), 5, 23), strict=True):
            daytime = name.startswith("Vande") or hours < 7
            classes = ["CC"] if daytime else (["3A", "2A"] if name.startswith("Rajdhani") else ["SL", "3A"])
            duration = _round5(hours * 60 * (0.8 if daytime else 1.0) * rng.uniform(0.95, 1.1))
            number = str(rng.choice([12, 22, 20])) + f"{rng.randint(100, 999)}"
            for cls in classes:
                label, per_km = TRAIN_CLASSES[cls]
                add(name, number, label, start, duration, max(180.0, km * per_km),
                    a.station.name, b.station.name, " ".join(notes) or None)

    else:
        km = road_km(a, b)
        hours = km / (32 if "hill" in (a.terrain, b.terrain) or "mountain" in (a.terrain, b.terrain) else 45)
        overnight = hours > 8
        for start in _departures(rng, 4, 17 if overnight else 6, 23 if overnight else 16):
            cls, per_km = BUS_CLASSES[0] if overnight and rng.random() < 0.6 else rng.choice(BUS_CLASSES)
            add(rng.choice(BUS_OPERATORS), f"Bus {rng.randint(100, 999)}", cls, start,
                _round5(hours * 60 * rng.uniform(0.95, 1.1)), max(250.0, km * per_km),
                f"{a.name} bus stand", f"{b.name} bus stand", None)

    options.sort(key=lambda o: o.depart)
    for i, o in enumerate(options, 1):  # stable, readable ids after sorting
        o.id = f"{mode[0]}{direction[0]}{i}"
    return options


def mode_summary(a: City, b: City, date: dt.date) -> list[dict]:
    """One card per mode: available or not, from-price and fastest journey, for the mode step."""
    cards = []
    for mode in MODES:
        reason = unavailable_reason(mode, a, b)
        options = [] if reason else search(mode, a, b, date)
        cards.append({
            "mode": mode,
            "available": bool(options),
            "reason": reason,
            "count": len(options),
            "from_price": min((o.price for o in options), default=None),
            "fastest_min": min((o.duration_min for o in options), default=None),
        })
    return cards
