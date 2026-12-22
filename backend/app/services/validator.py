"""Validator: hard rules over a finished plan. Errors trigger re-planning; warnings are shown.

It deliberately re-checks the itinerary builder's output against the raw attraction facts
(closed days, seasons, opening hours): the planner verifies its own work instead of
trusting any single component, LLM or not.
"""

import datetime as dt

from app.domain.attraction import Attraction
from app.domain.common import TransportMode
from app.domain.geo import City
from app.domain.plan import ActivityKind, DayKind, Issue, IssueCode, Severity, TripPlan
from app.services.itinerary import PACE
from app.services.pricing import SEASON_PROFILES

OFF_SEASON_THRESHOLD = 0.7


def validate(plan: TripPlan, city: City, attractions: dict[int, Attraction]) -> list[Issue]:
    r = plan.request
    issues: list[Issue] = []

    def add(code: IssueCode, severity: Severity, message: str, **details) -> None:
        issues.append(Issue(code=code, severity=severity, message=message, details=details))

    # ---------------------------------------------------------- completeness
    if plan.outbound is None:
        add(IssueCode.NO_OUTBOUND, Severity.ERROR, "No way to get there on the chosen date.")
    if not r.one_way and plan.return_journey is None:
        add(IssueCode.NO_RETURN, Severity.ERROR, "No way back on the chosen date.")
    if (r.nights or 0) > 0 and plan.stay is None:
        add(IssueCode.NO_STAY, Severity.ERROR, "No hotel matches the group and preferences.")
    if plan.outbound is None or (not r.one_way and plan.return_journey is None):
        return issues

    # ---------------------------------------------------------------- budget
    if r.budget_total is not None and plan.costs.total > r.budget_total:
        add(IssueCode.OVER_BUDGET, Severity.ERROR,
            f"Estimated total ₹{plan.costs.total:,} is over the ₹{r.budget_total:,} budget.",
            total=plan.costs.total, budget=r.budget_total,
            shortfall=plan.costs.total - r.budget_total)

    # ------------------------------------------------------------- transport
    for j in (plan.outbound, plan.return_journey):
        if j is None:
            continue
        label = "outbound" if j.direction == "outbound" else "return"
        if j.min_confirm_probability < 0.9:
            add(IssueCode.WAITLIST_RISK, Severity.WARNING,
                f"The {label} train ticket is not confirmed yet "
                f"(~{j.min_confirm_probability:.0%} chance of confirmation).",
                direction=label, probability=j.min_confirm_probability)
        if "self_transfer" in j.risk_flags:
            add(IssueCode.SELF_TRANSFER, Severity.WARNING,
                f"The {label} connection uses separate tickets: re-check bags and allow time; "
                "a delay on the first flight is not protected.", direction=label)
        if ("overnight" in j.risk_flags and j.main_mode is TransportMode.BUS
                and (r.travellers.children or r.travellers.seniors)):
            add(IssueCode.OVERNIGHT_BUS_VULNERABLE, Severity.WARNING,
                f"The {label} trip is an overnight bus, tiring with children or seniors.",
                direction=label)

        if "night_drive" in j.risk_flags:
            vulnerable = bool(r.travellers.children or r.travellers.seniors)
            add(IssueCode.NIGHT_DRIVE, Severity.WARNING if vulnerable else Severity.INFO,
                f"The {label} journey includes a long road transfer at night; book a reputable "
                "taxi with a rested driver" + (", and keep the children and seniors comfortable."
                                               if vulnerable else "."), direction=label)

    arrival = plan.outbound.arrival
    room_ready = plan.stay is not None and plan.stay.check_in < arrival.date()
    if arrival.hour < 6 and room_ready:
        add(IssueCode.LATE_ARRIVAL, Severity.INFO,
            f"You arrive at {arrival:%H:%M}, so the room is booked from the night before and "
            "you can check in straight away.")
    elif arrival.hour >= 22 or arrival.hour < 5:
        add(IssueCode.LATE_ARRIVAL, Severity.WARNING,
            f"You arrive at {arrival:%H:%M}; the hotel should be told about a late check-in.")
    elif arrival.hour < 9 and plan.stay:
        add(IssueCode.EARLY_ARRIVAL, Severity.INFO,
            f"You arrive at {arrival:%H:%M}, before check-in "
            f"({plan.stay.hotel.check_in_time:%H:%M}); ask for early check-in or store bags.")
    if plan.stay and r.start_date and plan.stay.check_in > r.start_date:
        add(IssueCode.NIGHTS_ADJUSTED, Severity.INFO,
            f"The outbound journey is overnight, so the hotel starts on "
            f"{plan.stay.check_in:%d %b} ({plan.stay.nights} night(s)).")

    full_days = sum(1 for d in plan.days if d.kind is DayKind.FULL)
    if r.nights and r.nights >= 1 and full_days == 0 and len(plan.days) <= 2:
        add(IssueCode.SHORT_TRIP, Severity.WARNING,
            "Travel takes up most of the trip; there is little time at the destination.")

    # -------------------------------------------------------------- weather
    wet = [d.date for d in plan.days if d.weather and d.weather.is_wet]
    if wet and len(wet) >= max(1, len(plan.days) // 2):
        add(IssueCode.BAD_WEATHER, Severity.WARNING,
            f"Rain is likely on {len(wet)} of {len(plan.days)} days; the plan leans on indoor sights.",
            dates=[d.isoformat() for d in wet])
    hot = [d.date for d in plan.days if d.weather and d.weather.is_extreme_heat]
    if hot:
        add(IssueCode.EXTREME_HEAT, Severity.WARNING,
            f"Temperatures reach 40°C+ on {len(hot)} day(s); sightseeing is kept to mornings "
            "and evenings.", dates=[d.isoformat() for d in hot])
    if r.start_date:
        month_factor = SEASON_PROFILES.get(city.season, SEASON_PROFILES["general"])[
            r.start_date.month - 1]
        if month_factor < OFF_SEASON_THRESHOLD:
            add(IssueCode.OFF_SEASON, Severity.INFO,
                f"{r.start_date:%B} is off-season for {city.name}: fewer crowds and lower prices, "
                "but some activities may be closed or weather-dependent.")

    # ------------------------------------------------------------ itinerary
    rules = PACE[r.preferences.pace]
    for day in plan.days:
        minutes = 0
        for act in day.activities:
            if act.kind is not ActivityKind.ATTRACTION:
                continue
            a = attractions.get(act.attraction_id)
            if a is None:
                continue
            minutes += a.duration_minutes
            if not a.open_on(day.date):
                add(IssueCode.ITINERARY_RULE, Severity.ERROR,
                    f"{a.name} is closed on {day.date:%A %d %b} but was scheduled.",
                    attraction=a.name, date=day.date.isoformat())
            if act.start.time() < a.opens or act.end.time() > a.closes:
                add(IssueCode.ITINERARY_RULE, Severity.ERROR,
                    f"{a.name} is scheduled outside its opening hours on {day.date:%d %b}.",
                    attraction=a.name)
        if minutes > max(rules.max_activity_minutes, 720):
            add(IssueCode.DAY_OVERLOADED, Severity.WARNING,
                f"{day.date:%d %b} is very full for a {r.preferences.pace.value} pace.")
        _check_no_overlap(day, add)
    return issues


def _check_no_overlap(day, add) -> None:
    prev_end: dt.datetime | None = None
    for act in day.activities:
        if prev_end and act.start < prev_end:
            add(IssueCode.ITINERARY_RULE, Severity.ERROR,
                f"Overlapping activities on {day.date:%d %b} ({act.name}).")
        prev_end = act.end
