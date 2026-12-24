"""Plain-Python checks on trip details and on the finished plan.

Each plan issue says how it can be fixed:
- "auto": safe to repair without asking (recompute the budget, renumber itinerary dates,
  rewrite the itinerary with feedback);
- "ask": needs the traveller (a missing selection, an over-budget plan they haven't approved).
"""

import datetime as dt
from dataclasses import asdict, dataclass

from app.knowledge import DAYS, attractions
from app.schemas import Budget, HotelOption, Itinerary, TransportOption, TripDetails

MAX_NIGHTS = 21
MAX_TRAVELLERS = 9

DETAIL_QUESTIONS = {
    "origin": "which city you're starting from",
    "destination": "where you'd like to go",
    "dates": "your travel dates (departure and return)",
    "travellers": "how many people are travelling",
}


def missing_details(d: TripDetails) -> list[str]:
    missing = [f for f in ("origin", "destination") if not getattr(d, f)]
    if not d.start_date or not d.end_date:
        missing.append("dates")
    if not d.travellers:
        missing.append("travellers")
    return missing


def detail_problems(d: TripDetails, today: dt.date) -> list[str]:
    problems = []
    if d.origin and d.origin == d.destination:
        problems.append("The starting city and the destination are the same.")
    if d.start_date and d.start_date < today:
        problems.append(f"The departure date {d.start_date:%d %b %Y} is in the past.")
    if d.start_date and d.end_date:
        if d.end_date <= d.start_date:
            problems.append("The return date must be after the departure date (at least one night).")
        elif d.nights > MAX_NIGHTS:
            problems.append(f"I can plan trips of up to {MAX_NIGHTS} nights.")
    if d.travellers is not None and not 1 <= d.travellers <= MAX_TRAVELLERS:
        problems.append(f"I can book for 1 to {MAX_TRAVELLERS} travellers.")
    if d.budget is not None and d.budget < 1000:
        problems.append("That budget looks too small: please give the total in rupees.")
    return problems


@dataclass
class Issue:
    code: str
    message: str
    fix: str  # "auto" or "ask"

    def dict(self) -> dict:
        return asdict(self)


def closed_day_clashes(itinerary: Itinerary, city_id: str) -> list[str]:
    """Sights scheduled on their weekly closing day (checked against the curated hours)."""
    clashes = []
    for a in attractions(city_id):
        closed = a.get("closed_days") or []
        if not closed:
            continue
        name = a["name"].lower()
        for day in itinerary.days:
            if day.date.weekday() in closed and any(name in act.title.lower() for act in day.activities):
                clashes.append(f"{a['name']} is closed on {DAYS[day.date.weekday()]} (day {day.day})")
    return clashes


def validate_plan(d: TripDetails, today: dt.date, outbound: TransportOption | None,
                  inbound: TransportOption | None, hotel: HotelOption | None, budget: Budget | None,
                  recalculated: Budget | None, budget_accepted: bool,
                  itinerary: Itinerary | None) -> list[Issue]:
    issues: list[Issue] = []
    missing = missing_details(d)
    if missing:
        issues.append(Issue("missing_details", f"Missing trip details: {', '.join(missing)}.", "ask"))
    for problem in detail_problems(d, today):
        issues.append(Issue("invalid_details", problem, "ask"))
    if issues:
        return issues  # nothing else can be judged without valid details

    if not outbound or not inbound:
        issues.append(Issue("missing_transport", "Transport isn't selected for both directions.", "ask"))
    else:
        if outbound.depart.date() != d.start_date or inbound.depart.date() != d.end_date:
            issues.append(Issue("transport_dates", "The selected journeys don't match the trip dates.", "ask"))
        elif inbound.depart <= outbound.arrive:
            issues.append(Issue("transport_order", "The return leaves before the outbound journey arrives.",
                                "ask"))
    if not hotel:
        issues.append(Issue("missing_hotel", "No hotel is selected.", "ask"))

    if budget and recalculated and (budget.total != recalculated.total or budget.nights != d.nights):
        issues.append(Issue("budget_stale",
                            f"The budget was worked out for {budget.nights} night(s) / ₹{budget.total:,}; "
                            f"the plan is {d.nights} night(s) / ₹{recalculated.total:,}.", "auto"))
    current = recalculated or budget
    if current and current.over_by and not budget_accepted:
        issues.append(Issue("over_budget", f"The plan is ₹{current.over_by:,} over the budget.", "ask"))

    if itinerary is None:
        issues.append(Issue("missing_itinerary", "There is no itinerary yet.", "auto"))
    else:
        days = d.nights + 1
        if len(itinerary.days) != days:
            issues.append(Issue("itinerary_length",
                                f"The itinerary has {len(itinerary.days)} day(s) but the trip has {days}.", "auto"))
        expected = [d.start_date + dt.timedelta(days=i) for i in range(len(itinerary.days))]
        if [p.date for p in itinerary.days] != expected:
            issues.append(Issue("itinerary_dates", "Itinerary dates don't follow the trip dates.", "auto"))
        for clash in closed_day_clashes(itinerary, d.destination):
            issues.append(Issue("closed_day", clash + ".", "auto"))
    return issues
