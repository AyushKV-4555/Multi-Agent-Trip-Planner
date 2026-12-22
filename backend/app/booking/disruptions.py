"""Disruption handling: something changed after booking; work out the impact and the options.

    supplier cancelled / waitlist not confirmed -> search replacements (same day first, with a
        higher bar on confirmation: there's no time left to wait), full refund of the old ticket
    hotel overbooked                            -> comparable hotels nearby, same or more stars
    delay                                       -> no rebooking; shift the journey, rebuild the
                                                   day's plan, flag a missed connection

Rebooking options always show the cost difference after the old refund, and "cancel the trip"
is always on the table. Nothing is rebooked without the traveller choosing.
"""

import datetime as dt

from pydantic import BaseModel, Field

from app.agents.stay import StayAgent, StayRelaxation
from app.agents.transport import TransportAgent, TransportRelaxation
from app.domain.booking import BookingItem, Disruption, DisruptionKind
from app.domain.plan import Journey, StayChoice, TripPlan

MAX_OPTIONS = 3


class DisruptionOption(BaseModel):
    label: str
    journey: Journey | None = None
    stay: StayChoice | None = None
    extra_cost: int = 0


class Assessment(BaseModel):
    disruption: Disruption
    headline: str
    options: list[DisruptionOption] = Field(default_factory=list)
    shifted: Journey | None = None        # delays: the journey with new times
    warnings: list[str] = Field(default_factory=list)


def shift_journey(j: Journey, minutes: int) -> Journey:
    """Delay every leg from the first ticketed one onwards (the taxi before it isn't delayed)."""
    delta = dt.timedelta(minutes=minutes)
    first_main = next(i for i, leg in enumerate(j.legs) if leg.mode.value != "cab")
    legs = tuple(leg if i < first_main else leg.model_copy(update={
        "departure": leg.departure + delta, "arrival": leg.arrival + delta})
        for i, leg in enumerate(j.legs))
    return j.model_copy(update={"legs": legs})


def _carrier(j: Journey) -> str:
    return " + ".join(leg.carrier for leg in j.legs if leg.mode.value != "cab")


def _sign(n: int) -> str:
    return f"+₹{n:,}" if n > 0 else ("no extra cost" if n == 0 else f"₹{-n:,} cheaper")


class DisruptionHandler:
    def __init__(self, transport: TransportAgent, stay: StayAgent) -> None:
        self._transport = transport
        self._stay = stay

    async def assess(self, plan: TripPlan, d: Disruption, booked: list[BookingItem]) -> Assessment:
        item = next((b for b in booked if b.component == d.component), None)
        paid = item.amount if item else 0
        if d.kind is DisruptionKind.DELAYED:
            return self._delay(plan, d)
        if d.kind is DisruptionKind.HOTEL_OVERBOOKED:
            return await self._hotel(plan, d, paid)
        return await self._transport_options(plan, d, paid)

    # ----------------------------------------------------------------- transport

    async def _transport_options(self, plan: TripPlan, d: Disruption, paid: int) -> Assessment:
        old = plan.outbound if d.component == "outbound" else plan.return_journey
        what = {"cancelled": "was cancelled by the operator",
                "waitlist_not_confirmed": "waitlisted ticket didn't confirm at chart preparation",
                }[d.kind.value]
        headline = f"Your {d.component} {old.main_mode.value} ({_carrier(old)}) {what}."
        relax = TransportRelaxation(nearby_gateways=True, min_confirm_probability=0.95)
        date = old.booking_ref.date if old.booking_ref else old.departure.date()
        found = await self._transport.find(plan.request, d.component, date, relax)

        def fits(j: Journey) -> bool:
            if j.id == old.id or j.booking_ref is None:
                return False
            if j.min_confirm_probability < 0.95:
                return False  # no more waitlists: the trip is close
            if d.component == "outbound" and plan.return_journey:
                return j.arrival < plan.return_journey.departure - dt.timedelta(hours=6)
            if d.component == "return" and plan.outbound:
                return j.departure > plan.outbound.arrival + dt.timedelta(hours=2)
            return True

        candidates = sorted((j for j in found.journeys if fits(j)), key=lambda j: -j.score)
        # Keep variety: best overall, cheapest, earliest arrival.
        picks: list[Journey] = []
        for j in (candidates[:1] + sorted(candidates, key=lambda j: j.booking_ref.price)[:1]
                  + sorted(candidates, key=lambda j: j.arrival)[:1] + candidates):
            if j not in picks:
                picks.append(j)
            if len(picks) == MAX_OPTIONS:
                break
        options = [DisruptionOption(
            label=(f"{j.main_mode.value.title()} {_carrier(j)}, "
                   f"{j.departure:%a %d %b %H:%M} → {j.arrival:%H:%M} "
                   f"({_sign(j.booking_ref.price - paid)} after your ₹{paid:,} refund)"),
            journey=j, extra_cost=j.booking_ref.price - paid) for j in picks]
        warnings = [] if options else ["No replacement with a confirmed seat on the same day."]
        return Assessment(disruption=d, headline=headline, options=options, warnings=warnings)

    # --------------------------------------------------------------------- hotel

    async def _hotel(self, plan: TripPlan, d: Disruption, paid: int) -> Assessment:
        old = plan.stay
        relax = StayRelaxation(exclude_hotel_ids=[old.hotel.id], min_stars=old.hotel.stars,
                               drop_area_preference=True)
        # Same nights as the booking (it may start the night before the trip for early arrivals).
        req = plan.request.model_copy(update={"start_date": old.check_in, "end_date": old.check_out})
        found = await self._stay.find(req, old.hotel.location, relax)
        same_dates = [c for c in found.candidates if c.hotel.id != old.hotel.id]
        options = [DisruptionOption(
            label=(f"{c.hotel.name} ({c.hotel.stars}★, {c.hotel.rating}/5), {c.hotel.area_name}: "
                   f"{_sign(c.total_cost - paid)} after your ₹{paid:,} refund"),
            stay=c, extra_cost=c.total_cost - paid)
            for c in sorted(same_dates, key=lambda c: (abs(c.total_cost - paid), -c.score))[:MAX_OPTIONS]]
        return Assessment(disruption=d, options=options,
                          headline=f"{old.hotel.name} has overbooked and can't honour your reservation.")

    # --------------------------------------------------------------------- delay

    def _delay(self, plan: TripPlan, d: Disruption) -> Assessment:
        old = plan.outbound if d.component == "outbound" else plan.return_journey
        shifted = shift_journey(old, d.delay_minutes)
        h, mnt = divmod(d.delay_minutes, 60)
        headline = (f"Your {d.component} {old.main_mode.value} is delayed by {h}h {mnt:02d}m: "
                    f"now arriving {shifted.arrival:%a %d %b %H:%M}.")
        warnings = []
        if "self_transfer" in old.risk_flags or "connection" in old.risk_flags:
            warnings.append("Check your connection: with separate tickets, a missed onward flight "
                            "is not protected.")
        if d.component == "outbound" and (shifted.arrival.hour >= 22 or shifted.arrival.hour < 5):
            warnings.append("I'd let the hotel know about the late check-in so the room isn't released.")
        if d.delay_minutes >= 120 and old.main_mode.value == "flight":
            warnings.append("Long delays may entitle you to meals, a refund or rebooking under the "
                            "airline's policy; ask at the airline desk.")
        return Assessment(disruption=d, headline=headline, shifted=shifted, warnings=warnings)
