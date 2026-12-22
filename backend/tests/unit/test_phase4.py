"""Phase 4 units: fault rules, price tolerance, delay shifting, refund rules."""

import datetime as dt

from app.booking.disruptions import shift_journey
from app.booking.gateway import FaultInjector
from app.booking.service import tolerance
from app.domain.common import TransportMode
from app.domain.plan import Journey, Leg
from app.domain.policies import CancellationPolicy, CancellationRule

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def test_faults_fire_once_but_prices_persist():
    f = FaultInjector.parse(["price:outbound=+15%", "payment=declined", " hold:stay = error "])
    assert f.price_factor("outbound") == 1.15 and f.price_factor("stay") == 1.0
    assert f.fire("payment") == "declined" and f.fire("payment") is None
    assert f.fire("hold", "stay") == "error" and f.fire("hold", "stay") is None
    assert f.price_factor("outbound") == 1.15  # the market doesn't heal itself


def test_tolerance_is_the_larger_of_500_or_2_percent():
    assert tolerance(10_000) == 500
    assert tolerance(60_000) == 1_200


def test_delay_shifts_the_ticketed_legs_not_the_taxi_to_the_airport():
    t = dt.datetime(2027, 1, 15, 6, 0, tzinfo=IST)
    legs = (Leg(mode=TransportMode.CAB, origin="home", destination="LKO", departure=t,
                arrival=t + dt.timedelta(minutes=40), cost=500, carrier="Taxi"),
            Leg(mode=TransportMode.FLIGHT, origin="LKO", destination="GOI",
                departure=t + dt.timedelta(hours=2), arrival=t + dt.timedelta(hours=4), cost=5000,
                carrier="IndiJet IJ1"),
            Leg(mode=TransportMode.CAB, origin="GOI", destination="city",
                departure=t + dt.timedelta(hours=4), arrival=t + dt.timedelta(hours=5), cost=800,
                carrier="Taxi"))
    j = Journey(id="x", direction="outbound", legs=legs, total_cost=6300,
                main_mode=TransportMode.FLIGHT)
    s = shift_journey(j, 90)
    assert s.departure == j.departure
    assert s.legs[1].departure == legs[1].departure + dt.timedelta(minutes=90)
    assert s.arrival == j.arrival + dt.timedelta(minutes=90)


def test_refund_rules_step_down_closer_to_departure():
    p = CancellationPolicy(refundable=True, summary="tiered", rules=(
        CancellationRule(hours_before=72, refund_pct=100, fee=0),
        CancellationRule(hours_before=24, refund_pct=50, fee=200)))
    assert p.refund_for(10_000, 100) == 10_000
    assert p.refund_for(10_000, 30) == 4_800
    assert p.refund_for(10_000, 5) == 0


def test_short_replies_are_never_lost():
    from app.agents.conversation import ChoiceOption, PendingKind, PendingQuestion
    from app.agents.intake import Intent, TripDetailsExtraction, correct_short_reply
    blank = TripDetailsExtraction(intent="plan_trip")
    actions = PendingQuestion(kind=PendingKind.CHOICE, text="?", options=[
        ChoiceOption(label="Yes", action="confirm_cancel"), ChoiceOption(label="No", action="keep")])
    assert correct_short_reply(blank, "approve", None, has_plan=True).intent is Intent.APPROVE
    assert correct_short_reply(blank, "approve", None, has_plan=False).intent is Intent.PLAN_TRIP
    assert correct_short_reply(blank, "yes", actions, has_plan=True).selected_option == 1
    assert correct_short_reply(blank, "option 2", actions, has_plan=True).selected_option == 2
    detailed = TripDetailsExtraction(intent="plan_trip", budget_total=50_000)
    assert correct_short_reply(detailed, "ok", None, has_plan=True).intent is Intent.PLAN_TRIP
