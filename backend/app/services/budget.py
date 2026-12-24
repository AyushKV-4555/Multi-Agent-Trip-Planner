"""Trip cost and a simple budget optimiser. Plain Python: every number can be explained."""

import itertools
import math
from dataclasses import dataclass

from app.schemas import Budget, HotelOption, TransportOption
from app.services.cities import City

FOOD_PER_PERSON_DAY = {"budget": 450, "mid": 700, "luxury": 1200}  # x city cost index
LOCAL_TRANSPORT_PER_CAR_DAY = 500  # cabs/autos for sightseeing, one car per 4 people


def calculate(city: City, travellers: int, nights: int, outbound: TransportOption,
              inbound: TransportOption, hotel: HotelOption, budget: int | None) -> Budget:
    days = nights + 1
    transport = (outbound.price + inbound.price) * travellers
    stay = hotel.price_per_night * hotel.rooms * nights
    food = round(FOOD_PER_PERSON_DAY[hotel.tier] * city.cost_index * travellers * days, -1)
    local = round(LOCAL_TRANSPORT_PER_CAR_DAY * city.cost_index * math.ceil(travellers / 4) * days, -1)
    total = int(transport + stay + food + local)
    return Budget(transport=transport, hotel=stay, local_transport=int(local), food=int(food), total=total,
                  budget=budget, nights=nights, over_by=max(0, total - budget) if budget else 0)


@dataclass
class Suggestion:
    outbound: TransportOption
    inbound: TransportOption
    hotel: HotelOption
    budget: Budget
    changes: list[str]  # human-readable, e.g. "hotel: Palm Court Hotel -> Green Leaf Lodge"
    saving: int


def optimise(city: City, travellers: int, nights: int, budget: int,
             current: tuple[TransportOption, TransportOption, HotelOption],
             outbound_options: list[TransportOption], return_options: list[TransportOption],
             hotels: list[HotelOption]) -> tuple[Suggestion | None, int]:
    """Cheapest-change combination that fits the budget.

    Tries every outbound x return x hotel combination (a few hundred at most) and keeps those
    within budget, preferring the fewest changes to what the traveller picked, then the better
    hotel, then the lower total. Returns (suggestion or None, lowest possible total).
    """
    out0, ret0, hotel0 = current
    base = calculate(city, travellers, nights, out0, ret0, hotel0, budget)
    best: tuple[tuple, Suggestion] | None = None
    lowest = base.total
    for out, ret, hotel in itertools.product(outbound_options, return_options, hotels):
        if out.mode != ret.mode:  # same mode both ways keeps the plan simple
            continue
        cost = calculate(city, travellers, nights, out, ret, hotel, budget)
        lowest = min(lowest, cost.total)
        if not cost.within:
            continue
        changed = [out.id != out0.id, ret.id != ret0.id, hotel.id != hotel0.id]
        mode_switch = out.mode != out0.mode
        key = (sum(changed) + mode_switch, -hotel.rating, cost.total)
        if best is None or key < best[0]:
            changes = []
            if changed[0]:
                changes.append(f"outbound: {_leg(out0)} → {_leg(out)}")
            if changed[1]:
                changes.append(f"return: {_leg(ret0)} → {_leg(ret)}")
            if changed[2]:
                changes.append(f"hotel: {hotel0.name} → {hotel.name} ({hotel.rating}★)")
            best = (key, Suggestion(out, ret, hotel, cost, changes, base.total - cost.total))
    return (best[1] if best else None), lowest


def _leg(t: TransportOption) -> str:
    return f"{t.operator} {t.depart:%H:%M} ({t.travel_class}, ₹{t.price:,})"
