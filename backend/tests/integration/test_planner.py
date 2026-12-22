"""End-to-end conversation scenarios through the LangGraph planner.

The LLM is scripted (deterministic, offline); everything else is real: providers on the seeded
test database, optimizer, itinerary builder, validator and the replan loop. "today" is pinned
to 2026-12-22, so prices and availability are reproducible.
"""

import datetime as dt
from dataclasses import replace

import httpx
import pytest

from app.agents.intake import IntakeAgent, TripDetailsExtraction
from app.agents.presenter import Presenter
from app.agents.replanner import RecoveryDecision, Replanner
from app.config import get_settings
from app.domain.common import TransportMode
from app.domain.plan import ActivityKind, IssueCode, TripPlan
from app.graph.context import PlannerContext, build_context
from app.graph.planner import TripPlanner
from app.llm.base import LLMError
from app.llm.fake import ScriptedLLM

pytestmark = pytest.mark.integration


def ex(**kw) -> TripDetailsExtraction:
    return TripDetailsExtraction(intent=kw.pop("intent", "plan_trip"), **kw)


@pytest.fixture(scope="session")
async def base_ctx(sessions, clock) -> PlannerContext:
    settings = get_settings().model_copy(update={"weather_provider": "climate"})
    async with httpx.AsyncClient() as http:
        return await build_context(settings, sessions, clock, http, llm=ScriptedLLM(),
                                   narrate=False)


def planner_with(base: PlannerContext, llm: ScriptedLLM) -> TripPlanner:
    ctx = replace(base, llm=llm, intake=IntakeAgent(llm, base.providers.places),
                  replanner=Replanner(llm, base.transport, base.clock),
                  presenter=Presenter(llm, base.providers.places))
    return TripPlanner(ctx)


def scripted(*extractions, decision=None) -> ScriptedLLM:
    llm = ScriptedLLM()
    llm.script(TripDetailsExtraction, *extractions)
    llm.script(RecoveryDecision, decision or LLMError("supervisor offline: use fallback order"))
    return llm


def assert_plan_invariants(plan: TripPlan) -> None:
    """Properties every presented plan must satisfy, whatever the scenario."""
    r = plan.request
    assert plan.outbound is not None
    if plan.return_journey:
        assert plan.return_journey.departure > plan.outbound.arrival
    if plan.stay:
        assert plan.stay.check_out == r.end_date
        assert plan.stay.check_in >= r.start_date
        if plan.outbound.arrival.hour < 6:
            assert plan.stay.check_in < plan.outbound.arrival.date(), "room ready on arrival"
    c = plan.costs
    assert c.total == c.outbound + c.return_ + c.stay + c.activities + c.daily_expenses
    for day in plan.days:
        prev_end = None
        for a in day.activities:
            assert a.end >= a.start
            if prev_end and a.kind is ActivityKind.ATTRACTION:
                assert a.start >= prev_end, f"overlap on {day.date}"
            if a.kind is ActivityKind.ATTRACTION:
                prev_end = a.end


async def test_happy_path_goa(base_ctx):
    p = planner_with(base_ctx, scripted(ex(
        origin="Lucknow", destination="Goa", start_date=dt.date(2027, 1, 15),
        end_date=dt.date(2027, 1, 18), adults=2, budget_total=100_000, interests=["beaches"])))
    res = await p.chat("4 days in Goa from Lucknow from 15 Jan, 2 adults, 1 lakh, beaches")
    assert res.pending is None
    plan = res.plan
    assert plan is not None and plan.is_valid
    assert_plan_invariants(plan)
    assert plan.costs.total <= 100_000
    assert len(plan.days) == 4
    assert sum(len(d.activities) for d in plan.days) >= 5
    assert "Lucknow → Goa" in res.reply
    assert any(e.startswith("validate: ok") for e in res.events)


async def test_asks_for_missing_details_then_plans(base_ctx):
    p = planner_with(base_ctx, scripted(
        ex(destination="jaipore"),
        ex(origin="delhi", start_date=dt.date(2027, 1, 10), end_date=dt.date(2027, 1, 13)),
        ex(adults=1)))
    r1 = await p.chat("I want to go to jaipore")
    assert r1.plan is None and r1.pending is not None
    assert "Jaipur" in r1.reply and "starting from" in r1.reply
    r2 = await p.chat("from delhi, 10 to 13 jan", r1.thread_id)
    assert "how many people" in r2.reply
    r3 = await p.chat("just me", r1.thread_id)
    assert r3.plan is not None and r3.plan.is_valid
    assert r3.plan.request.travellers.adults == 1
    assert_plan_invariants(r3.plan)


async def test_unknown_city_and_past_dates_are_rejected_politely(base_ctx):
    p = planner_with(base_ctx, scripted(ex(origin="Delhi", destination="Atlantis")))
    r = await p.chat("Delhi to Atlantis")
    assert r.plan is None and "don't cover" in r.reply

    p = planner_with(base_ctx, scripted(ex(origin="Delhi", destination="Goa",
                                           start_date=dt.date(2026, 12, 1),
                                           end_date=dt.date(2026, 12, 4), adults=2)))
    r = await p.chat("Delhi to Goa 1 to 4 Dec 2026 for 2")
    assert r.plan is None and "in the past" in r.reply


async def test_greeting_and_off_topic(base_ctx):
    p = planner_with(base_ctx, scripted(ex(intent="greeting"), ex(intent="off_topic")))
    r = await p.chat("hi")
    assert "plan trips within India" in r.reply
    r = await p.chat("what's the capital of France?", r.thread_id)
    assert "only help with planning trips" in r.reply


async def test_impossible_budget_asks_with_options_then_recovers(base_ctx):
    p = planner_with(base_ctx, scripted(
        ex(origin="Mumbai", destination="Leh", start_date=dt.date(2027, 1, 5),
           end_date=dt.date(2027, 1, 9), adults=2, budget_total=15_000),
        ex(selected_option=1)))
    r = await p.chat("Mumbai to Leh 5 to 9 Jan, 2 adults, budget 15000")
    assert r.pending is not None and r.pending.options
    assert sum(e.startswith("replan #") for e in r.events) == get_settings().max_replans
    first = r.pending.options[0]
    assert "Increase the budget" in first.label
    new_budget = first.patch["budget_total"]
    assert new_budget > 15_000

    r2 = await p.chat("1", r.thread_id)
    assert r2.plan is not None and r2.plan.is_valid, [i.message for i in r2.plan.errors]
    assert r2.plan.request.budget_total == new_budget
    assert r2.plan.costs.total <= new_budget
    assert_plan_invariants(r2.plan)


async def test_avoid_flights_is_respected(base_ctx):
    p = planner_with(base_ctx, scripted(ex(
        origin="Delhi", destination="Manali", start_date=dt.date(2027, 1, 20),
        end_date=dt.date(2027, 1, 24), adults=2, children=1, seniors=1,
        avoid_modes=[TransportMode.FLIGHT])))
    r = await p.chat("Manali from Delhi 20-24 Jan, family of four, no flights")
    plan = r.plan
    assert plan is not None and plan.is_valid
    for j in (plan.outbound, plan.return_journey):
        assert all(leg.mode is not TransportMode.FLIGHT for leg in j.legs)
    assert plan.stay.rooms >= 2
    assert_plan_invariants(plan)


async def test_taj_mahal_never_scheduled_on_friday(base_ctx):
    # 15 Jan 2027 is a Friday; the Taj Mahal is closed on Fridays.
    p = planner_with(base_ctx, scripted(ex(
        origin="Delhi", destination="Agra", start_date=dt.date(2027, 1, 14),
        end_date=dt.date(2027, 1, 17), adults=2, interests=["history"])))
    r = await p.chat("Agra from Delhi 14 to 17 Jan, 2 adults")
    plan = r.plan
    assert plan is not None and plan.is_valid
    taj_days = [d.date for d in plan.days for a in d.activities if a.name == "Taj Mahal"]
    assert taj_days, "the must-see should be scheduled on another day"
    assert all(d.weekday() != 4 for d in taj_days)


async def test_supervisor_choice_is_used_when_allowed(base_ctx):
    decision = RecoveryDecision(action="cheapest_combination", reason="Keeping your hotel style.")
    p = planner_with(base_ctx, scripted(ex(
        origin="Lucknow", destination="Goa", start_date=dt.date(2027, 1, 15),
        end_date=dt.date(2027, 1, 18), adults=2, budget_total=60_000), decision=decision))
    r = await p.chat("Goa from Lucknow 15-18 Jan, 2 adults, 60k")
    assert any("cheapest_combination" in e for e in r.events)
    if r.plan and r.plan.is_valid:
        assert "Keeping your hotel style." in r.plan.recovery_actions


async def test_changing_a_detail_replans_from_scratch(base_ctx):
    p = planner_with(base_ctx, scripted(
        ex(origin="Delhi", destination="Jaipur", start_date=dt.date(2027, 1, 10),
           end_date=dt.date(2027, 1, 13), adults=2),
        ex(hotel_area_tags=["old_city"])))
    r1 = await p.chat("Jaipur from Delhi 10-13 Jan for 2")
    assert r1.plan and r1.plan.is_valid
    r2 = await p.chat("can we stay in the old city?", r1.thread_id)
    assert r2.plan and r2.plan.version > r1.plan.version
    assert "old_city" in r2.plan.stay.hotel.area_tags or any(
        i.code is IssueCode.NO_STAY for i in r2.plan.issues) or r2.plan.recovery_actions


async def test_summary_is_added_when_grounded(base_ctx):
    llm = scripted(ex(origin="Delhi", destination="Jaipur", start_date=dt.date(2027, 1, 10),
                      end_date=dt.date(2027, 1, 13), adults=1))
    llm._text_reply = "A short heritage break in the Pink City, with forts and bazaars."
    p = planner_with(base_ctx, llm)
    p.ctx.narrate = True
    r = await p.chat("Jaipur from Delhi 10-13 Jan, solo")
    assert r.reply.startswith("A short heritage break")

    llm2 = scripted(ex(origin="Delhi", destination="Jaipur", start_date=dt.date(2027, 1, 10),
                       end_date=dt.date(2027, 1, 13), adults=1))
    llm2._text_reply = "Everything costs just ₹999 and your train leaves at 04:44."
    p2 = planner_with(base_ctx, llm2)
    p2.ctx.narrate = True
    r2 = await p2.chat("Jaipur from Delhi 10-13 Jan, solo")
    assert "₹999" not in r2.reply and r2.reply.startswith("## Delhi → Jaipur")
