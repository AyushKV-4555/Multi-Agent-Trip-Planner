"""Partial re-planning: turn "what the traveller changed" into "what must be recomputed".

Two mechanisms:
  * dirty set: which searches re-run (a hotel-area change doesn't repeat flight searches);
  * pins: parts of the current plan the optimizer must keep, so changing the hotel doesn't
    quietly swap the flights too. A budget change unpins everything (re-optimise freely).
Relative requests ("a cheaper hotel") become constraints against the current plan.
"""

from app.agents.intake import Adjustment
from app.agents.replanner import Relaxations
from app.domain.plan import TripPlan

SEARCHES = ("outbound", "return", "stay", "weather", "guide")

FIELD_DIRTY: dict[str, set[str]] = {
    "origin_city_id": {"outbound", "return"},
    "destination_city_id": set(SEARCHES),
    "start_date": {"outbound", "stay", "weather", "guide"},
    "end_date": {"return", "stay", "weather"},
    "travellers": {"outbound", "return", "stay"},
    "one_way": {"return", "stay"},
    "budget_total": set(),
    "preferences.style": {"outbound", "return", "stay"},
    "preferences.avoid_modes": {"outbound", "return"},
    "preferences.preferred_modes": {"outbound", "return"},
    "preferences.hotel_area_tags": {"stay"},
    "preferences.min_hotel_stars": {"stay"},
    "preferences.diet": {"stay", "guide"},
    "preferences.pace": set(),        # itinerary only
    "preferences.interests": set(),   # itinerary only
    "preferences.notes": set(),
}

ADJUSTMENT_DIRTY = {
    Adjustment.CHEAPER_HOTEL: {"stay"},
    Adjustment.BETTER_HOTEL: {"stay"},
    Adjustment.DIFFERENT_HOTEL: {"stay"},
    Adjustment.CHEAPER_TRANSPORT: {"outbound", "return"},
    Adjustment.FASTER_TRANSPORT: {"outbound", "return"},
}


def dirty_for(changed: list[str], adjustments: list[Adjustment]) -> set[str]:
    out: set[str] = set()
    for f in changed:
        out |= FIELD_DIRTY.get(f, set(SEARCHES))  # unknown field: be safe, redo everything
    for a in adjustments:
        out |= ADJUSTMENT_DIRTY[a]
    return out


def constraints_for(adjustments: list[Adjustment], plan: TripPlan) -> Relaxations:
    relax = Relaxations()
    s, o, r = plan.stay, plan.outbound, plan.return_journey
    for a in adjustments:
        if a is Adjustment.CHEAPER_HOTEL and s:
            relax.stay.max_total = s.total_cost
            relax.stay.exclude_hotel_ids.append(s.hotel.id)
        elif a is Adjustment.BETTER_HOTEL and s:
            relax.stay.min_stars = min(s.hotel.stars + 1, 5)
            relax.stay.min_rating = s.hotel.rating
        elif a is Adjustment.DIFFERENT_HOTEL and s:
            relax.stay.exclude_hotel_ids.append(s.hotel.id)
        elif a is Adjustment.CHEAPER_TRANSPORT:
            relax.transport.max_cost = {k: j.total_cost for k, j in (("outbound", o), ("return", r)) if j}
        elif a is Adjustment.FASTER_TRANSPORT:
            relax.transport.max_minutes = {k: j.door_to_door_minutes
                                           for k, j in (("outbound", o), ("return", r)) if j}
    return relax


def pins_for(plan: TripPlan, dirty: set[str], changed: list[str]) -> dict[str, str]:
    if "budget_total" in changed:
        return {}
    pins: dict[str, str] = {}
    if plan.outbound and "outbound" not in dirty:
        pins["outbound"] = plan.outbound.id
    if plan.return_journey and "return" not in dirty:
        pins["return"] = plan.return_journey.id
    if plan.stay and "stay" not in dirty:
        pins["stay"] = plan.stay.offer_id
    return pins
