"""Budget optimizer: choose the best (outbound, return, stay) combination.

Exhaustive over the shortlists (8 x 8 x 10 = 640 combinations at most), so the result is
the true optimum for the candidates, not a heuristic. The LLM never does this arithmetic.
"""

import datetime as dt
import itertools
from enum import StrEnum

from pydantic import BaseModel

from app.agents.stay import stay_cost_from
from app.domain.geo import City
from app.domain.plan import CostBreakdown, Journey, StayChoice
from app.domain.trip import TravelStyle, TripRequest
from app.services.costs import daily_expenses

# How much each part matters to the traveller's overall satisfaction.
WEIGHTS = {TravelStyle.BUDGET: (0.5, 0.5), TravelStyle.COMFORT: (0.45, 0.55),
           TravelStyle.LUXURY: (0.4, 0.6)}


class Infeasible(StrEnum):
    NO_OUTBOUND = "no_outbound"
    NO_RETURN = "no_return"
    NO_STAY = "no_stay"
    NO_COMPATIBLE = "no_compatible"  # e.g. every outbound arrives after the trip ends


class Selection(BaseModel):
    outbound: Journey
    return_journey: Journey | None
    stay: StayChoice | None
    costs: CostBreakdown
    utility: float


class OptimizationResult(BaseModel):
    best: Selection | None = None
    cheapest: Selection | None = None
    within_budget: bool = True
    shortfall: int = 0
    infeasible: Infeasible | None = None


def optimize(*, request: TripRequest, city: City, outbound: list[Journey], returns: list[Journey],
             stays: list[StayChoice], activity_estimate: int, prefer_cheapest: bool = False
             ) -> OptimizationResult:
    nights = request.nights or 0
    if not outbound:
        return OptimizationResult(infeasible=Infeasible.NO_OUTBOUND)
    if not request.one_way and not returns:
        return OptimizationResult(infeasible=Infeasible.NO_RETURN)
    if nights > 0 and not stays:
        return OptimizationResult(infeasible=Infeasible.NO_STAY)

    w_transport, w_stay = WEIGHTS[request.preferences.style]
    selections: list[Selection] = []
    for o, r, s in itertools.product(outbound, returns or [None], stays or [None]):
        if r is not None and r.departure <= o.arrival + dt.timedelta(hours=2):
            continue
        arrival_day = o.arrival.date()
        stay = None
        if s is not None:
            # Arriving before 06:00 means you need the room from the previous night,
            # otherwise you wait hours for the afternoon check-in.
            needs_room_from = arrival_day - dt.timedelta(days=1) if o.arrival.hour < 6 else arrival_day
            check_in = max(request.start_date, needs_room_from)
            if check_in >= s.check_out:
                continue  # arrives after the last night
            if check_in != s.check_in:
                stay = s.model_copy(update={"check_in": check_in,
                                            "total_cost": stay_cost_from(s, check_in)})
            else:
                stay = s
        last_day = r.departure.date() if r else request.end_date or arrival_day
        days_there = max((last_day - arrival_day).days + 1, 1)
        costs = CostBreakdown(
            outbound=o.total_cost, return_=r.total_cost if r else 0,
            stay=stay.total_cost if stay else 0, activities=activity_estimate,
            daily_expenses=daily_expenses(request.travellers, request.preferences.style,
                                          city.cost_index, days_there),
            budget=request.budget_total)
        transport_score = (o.score + (r.score if r else o.score)) / 2
        utility = w_transport * transport_score + w_stay * (stay.score if stay else 50)
        selections.append(Selection(outbound=o, return_journey=r, stay=stay, costs=costs,
                                    utility=round(utility, 2)))

    if not selections:
        return OptimizationResult(infeasible=Infeasible.NO_COMPATIBLE)

    cheapest = min(selections, key=lambda x: (x.costs.total, -x.utility))
    budget = request.budget_total
    if budget is not None:
        feasible = [x for x in selections if x.costs.total <= budget]
        if not feasible:
            return OptimizationResult(best=cheapest, cheapest=cheapest, within_budget=False,
                                      shortfall=cheapest.costs.total - budget)
        pool = feasible
    else:
        pool = selections
    if prefer_cheapest:
        best = min(pool, key=lambda x: (x.costs.total, -x.utility))
    else:
        best = max(pool, key=lambda x: (x.utility, -x.costs.total))
    return OptimizationResult(best=best, cheapest=cheapest, within_budget=True)
