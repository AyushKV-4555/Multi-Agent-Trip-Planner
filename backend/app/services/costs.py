"""Cost rules shared by every agent, so the optimizer and validator agree on the numbers."""

import math

from app.domain.geo import Terrain
from app.domain.trip import Travellers, TravelStyle

# Food + local transport per person per day, at cost_index 1.0.
DAILY_SPEND = {TravelStyle.BUDGET: 900, TravelStyle.COMFORT: 1800, TravelStyle.LUXURY: 3800}
CHILD_FACTOR = 0.6

CAB_BASE = 150
CAB_PER_KM = {"plain": 16, "hill": 22}
CAB_SEATS = 4

# Arrive this early before departure.
BOARDING_BUFFER_MIN = {"flight": 90, "train": 30, "bus": 15}


def rooms_needed(t: Travellers) -> int:
    """Two adults per room; children can share (three people per room at most)."""
    grown_ups = t.adults + t.seniors
    return max(1, math.ceil(grown_ups / 2), math.ceil(t.total / 3))


def cab_fare(road_km: float, travellers: int, terrain: Terrain = Terrain.PLAIN) -> int:
    per_km = CAB_PER_KM["hill"] if terrain in (Terrain.HILL, Terrain.MOUNTAIN) else CAB_PER_KM["plain"]
    vehicles = math.ceil(travellers / CAB_SEATS)
    return int(round((CAB_BASE + per_km * road_km) * vehicles, -1))


def daily_expenses(t: Travellers, style: TravelStyle, cost_index: float, days: int) -> int:
    people = t.adults + t.seniors + t.children * CHILD_FACTOR
    return int(round(DAILY_SPEND[style] * cost_index * people * max(days, 1), -2))


def attraction_fee(fee: int, t: Travellers) -> int:
    """Entry fees: children typically pay about half."""
    return int(round(fee * (t.adults + t.seniors) + fee * 0.5 * t.children))
