"""Deterministic demand, pricing and availability model for the synthetic inventory.

Everything here is a pure function of (inventory item, travel date, today). No randomness
at query time: the same search on the same "today" always returns the same answer, which
is what makes the eval suite reproducible. "Noise" comes from a stable hash, not `random`.

Shape of the model (it mimics real revenue management):
  demand      = season(month) x festival x weekend x route popularity x noise
  final load  = how full the flight/train/hotel ends up on the day (from demand)
  booked now  = final load x booking curve(days before departure)
  price       = base x demand x advance-purchase x scarcity
"""

import datetime as dt
import hashlib
from bisect import bisect_right

# Month multipliers (Jan..Dec) per destination season profile.
SEASON_PROFILES: dict[str, tuple[float, ...]] = {
    #                    J     F     M     A     M     J     J     A     S     O     N     D
    "general":          (1.05, 1.0, 0.95, 0.9, 0.95, 0.9, 0.85, 0.85, 0.9, 1.0, 1.05, 1.15),
    "plains_north":     (1.1, 1.05, 1.0, 0.85, 0.75, 0.75, 0.8, 0.8, 0.9, 1.1, 1.15, 1.2),
    "plains_east":      (1.1, 1.05, 0.95, 0.85, 0.8, 0.8, 0.8, 0.8, 0.95, 1.2, 1.1, 1.15),
    "plains_west":      (1.1, 1.05, 0.95, 0.85, 0.8, 0.8, 0.8, 0.8, 0.9, 1.1, 1.1, 1.15),
    "south_coastal":    (1.15, 1.1, 1.0, 0.9, 0.9, 0.8, 0.8, 0.8, 0.85, 0.95, 1.0, 1.2),
    "beach":            (1.4, 1.3, 1.1, 0.9, 0.8, 0.6, 0.6, 0.6, 0.7, 1.0, 1.3, 1.55),
    "kerala":           (1.35, 1.3, 1.1, 1.0, 0.85, 0.65, 0.65, 0.75, 0.85, 1.0, 1.2, 1.45),
    "heritage_rajasthan": (1.3, 1.25, 1.1, 0.8, 0.6, 0.6, 0.7, 0.75, 0.85, 1.15, 1.3, 1.45),
    "heritage_south":   (1.3, 1.2, 1.0, 0.75, 0.65, 0.6, 0.65, 0.7, 0.8, 1.05, 1.25, 1.35),
    "desert":           (1.45, 1.35, 1.1, 0.7, 0.5, 0.45, 0.5, 0.55, 0.7, 1.1, 1.4, 1.6),
    "hill_north":       (1.05, 0.95, 1.0, 1.15, 1.45, 1.5, 0.8, 0.75, 0.95, 1.15, 1.0, 1.25),
    "hill_east":        (0.85, 0.85, 1.05, 1.3, 1.4, 1.1, 0.7, 0.7, 0.95, 1.45, 1.2, 1.1),
    "hill_south":       (1.1, 1.05, 1.15, 1.35, 1.45, 0.85, 0.7, 0.75, 0.9, 1.05, 1.0, 1.25),
    "hill_rajasthan":   (1.0, 0.95, 1.0, 1.15, 1.35, 1.2, 0.85, 0.85, 0.9, 1.15, 1.2, 1.3),
    "himalayan":        (0.4, 0.4, 0.5, 0.75, 1.2, 1.6, 1.6, 1.5, 1.2, 0.8, 0.5, 0.45),
    "kashmir":          (0.95, 0.9, 1.0, 1.35, 1.5, 1.5, 1.3, 1.2, 1.15, 1.15, 0.8, 0.9),
    "rishikesh":        (1.0, 1.05, 1.25, 1.25, 1.15, 1.0, 0.65, 0.65, 0.95, 1.2, 1.15, 1.1),
    "northeast":        (1.05, 1.0, 1.0, 1.05, 1.0, 0.85, 0.75, 0.75, 0.85, 1.15, 1.2, 1.2),
}

# Nationwide demand spikes (inclusive windows).
FESTIVAL_WINDOWS: tuple[tuple[dt.date, dt.date, float, str], ...] = (
    (dt.date(2026, 11, 6), dt.date(2026, 11, 11), 1.3, "Diwali"),
    (dt.date(2026, 12, 20), dt.date(2027, 1, 2), 1.35, "Christmas & New Year"),
    (dt.date(2027, 3, 19), dt.date(2027, 3, 23), 1.15, "Holi"),
    (dt.date(2027, 10, 26), dt.date(2027, 10, 31), 1.3, "Diwali"),
    (dt.date(2027, 12, 20), dt.date(2028, 1, 2), 1.35, "Christmas & New Year"),
)


def unit_hash(*parts: object) -> float:
    """Stable pseudo-random number in [0, 1) from the given parts."""
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def _between(lo: float, hi: float, *parts: object) -> float:
    return lo + (hi - lo) * unit_hash(*parts)


def _clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def _interp(x: float, xs: tuple[float, ...], ys: tuple[float, ...]) -> float:
    """Piecewise-linear interpolation; xs ascending, clamps at the ends."""
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    i = bisect_right(xs, x)
    x0, x1, y0, y1 = xs[i - 1], xs[i], ys[i - 1], ys[i]
    return y0 + (y1 - y0) * (x - x0) / (x1 - x0)


def festival_on(date: dt.date) -> tuple[float, str | None]:
    for start, end, mult, name in FESTIVAL_WINDOWS:
        if start <= date <= end:
            return mult, name
    return 1.0, None


def demand(date: dt.date, season: str, popularity: float, key: str) -> float:
    """Relative demand on `date` (1.0 = typical). Same inputs, same output."""
    month = SEASON_PROFILES.get(season, SEASON_PROFILES["general"])[date.month - 1]
    fest, _ = festival_on(date)
    weekend = 1.12 if date.weekday() in (4, 5, 6) else 1.0
    noise = _between(0.88, 1.14, "demand", key, date)
    return month * fest * weekend * popularity * noise


# Share of the final load already sold N days before departure.
_FLIGHT_CURVE = ((0, 2, 7, 14, 30, 60, 90), (1.0, 0.96, 0.87, 0.77, 0.6, 0.42, 0.28))
_TRAIN_CURVE = ((0, 2, 7, 15, 30, 45, 60), (1.0, 0.98, 0.93, 0.85, 0.72, 0.6, 0.5))
_HOTEL_CURVE = ((0, 3, 7, 14, 30, 60, 90), (1.0, 0.93, 0.85, 0.74, 0.58, 0.4, 0.3))
_BUS_CURVE = ((0, 1, 3, 7, 14, 30), (1.0, 0.9, 0.75, 0.55, 0.4, 0.25))


def _days_ahead(date: dt.date, today: dt.date) -> int:
    return (date - today).days


# ------------------------------------------------------------------------- flights


def flight_quote(
    *,
    flight_no: str,
    date: dt.date,
    today: dt.date,
    base_fare: int,
    seats: int,
    departure_hour: int,
    season: str,
    popularity: float,
) -> tuple[int, int]:
    """(price per person, seats left). Seats left 0 means sold out."""
    days = _days_ahead(date, today)
    d = demand(date, season, popularity, flight_no)
    final_load = _clamp(0.62 + 0.45 * (d - 1) + _between(-0.12, 0.16, "lf", flight_no, date),
                        0.3, 1.1)
    booked = final_load * _interp(days, *_FLIGHT_CURVE)
    seats_left = 0 if booked >= 1 else max(0, round(seats * (1 - booked)))
    if 0 < seats_left < 2:
        seats_left = 0

    advance = _interp(days, (0, 3, 7, 14, 21, 30, 60), (1.9, 1.55, 1.3, 1.12, 1.02, 0.95, 0.85))
    scarcity = 1 + max(0.0, booked - 0.7) * 1.6
    time_of_day = 0.9 if departure_hour < 6 or departure_hour >= 22 else (
        1.06 if departure_hour in (7, 8, 9, 18, 19, 20) else 1.0)
    price = (base_fare * (0.8 + 0.25 * d) * advance * scarcity * time_of_day
             * _between(0.96, 1.04, "fare", flight_no, date))
    return int(round(price, -1)), seats_left


# -------------------------------------------------------------------------- trains

TRAIN_CLASS_DEMAND = {"SL": 1.12, "3A": 1.1, "2A": 0.96, "1A": 0.82, "CC": 1.0, "EC": 0.85}
TRAIN_ADVANCE_RESERVATION_DAYS = 60


def train_availability(
    *,
    train_no: str,
    travel_class: str,
    date: dt.date,
    today: dt.date,
    capacity: int,
    season: str,
    popularity: float,
) -> tuple[str, int, float]:
    """(status, count, confirm probability). Status values match AvailabilityStatus."""
    days = _days_ahead(date, today)
    if days < 0:
        return "DEPARTED", 0, 0.0
    if days > TRAIN_ADVANCE_RESERVATION_DAYS:
        return "NOT_OPEN", 0, 0.0

    d = demand(date, season, popularity, train_no) * TRAIN_CLASS_DEMAND.get(travel_class, 1.0)
    final_occ = _clamp(0.7 + 0.5 * (d - 1) + _between(-0.12, 0.2, "occ", train_no,
                                                        travel_class, date), 0.35, 1.35)
    booked = final_occ * _interp(days, *_TRAIN_CURVE)

    if booked < 0.98:
        return "AVAILABLE", max(1, round(capacity * (1 - booked))), 1.0
    if booked < 1.04 and travel_class in ("SL", "3A"):
        rac = max(1, round((booked - 0.98) * capacity * 0.6))
        return "RAC", rac, 0.9
    wl = max(1, round((booked - 1.0) * capacity * 0.7))
    # Cancellations clear part of the waitlist; more time left means more cancellations.
    clears = capacity * (0.06 + 0.1 * min(days, 30) / 30)
    prob = _clamp(1.15 - wl / max(clears, 1), 0.03, 0.95)
    return "WAITLIST", wl, round(prob, 2)


# ---------------------------------------------------------------------------- buses


def bus_quote(
    *, route_id: int, date: dt.date, today: dt.date, base_fare: int, seats: int,
    season: str, popularity: float,
) -> tuple[int, int]:
    days = _days_ahead(date, today)
    d = demand(date, season, popularity, f"bus{route_id}")
    final_load = _clamp(0.6 + 0.4 * (d - 1) + _between(-0.15, 0.2, "bl", route_id, date),
                        0.25, 1.08)
    booked = final_load * _interp(days, *_BUS_CURVE)
    seats_left = 0 if booked >= 1 else max(0, round(seats * (1 - booked)))
    price = base_fare * (0.88 + 0.2 * d) * (1 + max(0.0, booked - 0.75))
    return int(round(price, -1)), seats_left


# --------------------------------------------------------------------------- hotels


def hotel_night_quote(
    *, room_type_id: int, night: dt.date, today: dt.date, base_price: int, total_rooms: int,
    season: str, popularity: float, business_city: bool,
) -> tuple[int, int]:
    """(price per room for this night, rooms left)."""
    days = _days_ahead(night, today)
    d = demand(night, season, popularity, f"room{room_type_id}")
    if business_city and night.weekday() < 4:
        d *= 1.08  # business hotels fill on weeknights
    final_occ = _clamp(0.6 + 0.42 * (d - 1) + _between(-0.15, 0.2, "ho", room_type_id, night),
                       0.2, 1.08)
    booked = final_occ * _interp(days, *_HOTEL_CURVE)
    rooms_left = 0 if booked >= 1 else max(0, int(total_rooms * (1 - booked)))
    scarcity = 1 + max(0.0, booked - 0.75) * 1.2
    price = (base_price * (0.78 + 0.25 * d) * scarcity
             * _between(0.95, 1.05, "hp", room_type_id, night))
    return int(round(price, -1)), rooms_left
