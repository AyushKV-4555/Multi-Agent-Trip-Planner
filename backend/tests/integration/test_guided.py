"""Guided booking: the traveller picks the travel mode, class and journeys, step by step.

Card clicks arrive as `choice` (no model call). Each test scripts only the extractions for typed
messages: an extra model call would find no script and fail the turn, so the tests also prove
that choosing costs no LLM quota.
"""

import dataclasses
import datetime as dt

from app.agents.guided import detect_class
from app.domain.common import TransportMode
from tests.integration.helpers import assert_plan_invariants, ex, planner_with, scripted

GOA = dict(origin="Mumbai", destination="Goa", start_date=dt.date(2027, 1, 15),
           end_date=dt.date(2027, 1, 18), adults=2, budget_total=90_000)


def guided(base_ctx, *extractions):
    ctx = dataclasses.replace(base_ctx, settings=base_ctx.settings.model_copy(
        update={"guided_planning": True}))
    return planner_with(ctx, scripted(*extractions))


def option(result, prefix: str) -> int:
    """1-based number of the first option whose action starts with `prefix`."""
    for i, o in enumerate(result.pending.options, 1):
        if (o.action or "").startswith(prefix):
            return i
    raise AssertionError(f"no {prefix} option in {[o.action for o in result.pending.options]}")


def actions(result) -> list[str]:
    return [o.action or "" for o in result.pending.options]


async def test_asks_how_to_plan_before_searching(base_ctx):
    p = guided(base_ctx, ex(**GOA))
    r = await p.chat("Lucknow to Goa")
    assert r.stage == "plan_mode" and r.plan is None
    assert actions(r) == ["plan:guided", "plan:auto"]
    assert r.pending.options[0].card["summary"].startswith("Mumbai → Goa")


async def test_plan_everything_keeps_the_one_go_behaviour(base_ctx):
    p = guided(base_ctx, ex(**GOA))
    r = await p.chat("Lucknow to Goa")
    r = await p.chat("Plan everything for me", r.thread_id, choice=2)
    assert r.awaiting_approval and r.plan.is_valid and r.stage == "review"


async def test_step_by_step_mode_class_and_journeys(base_ctx):
    p = guided(base_ctx, ex(**GOA))
    r = await p.chat("Lucknow to Goa")
    r = await p.chat("Let me choose each step", r.thread_id, choice=1)
    # Travel mode, each with a real "from" price and option count.
    assert r.stage == "outbound" and r.pending.options[0].card["kind"] == "mode"
    modes = {o.card["mode"] for o in r.pending.options}
    assert len(modes) >= 2
    assert all(o.card["from_price"] > 0 and o.card["count"] > 0 for o in r.pending.options)

    r = await p.chat("Train", r.thread_id, choice=option(r, "mode:outbound:train"))
    assert r.pending.options[0].card["kind"] == "class"
    classes = [o.card["class"] for o in r.pending.options]
    assert set(classes) <= {"SL", "3A", "2A", "1A", "CC", "EC"} and len(classes) >= 2

    r = await p.chat(classes[0], r.thread_id, choice=1)
    cards = [o.card for o in r.pending.options if o.card["kind"] == "journey"]
    assert 1 <= len(cards) <= 4
    assert all(c["journey"]["main_mode"] == "train" for c in cards)
    assert all(c["journey"]["booking_ref"]["option"] == classes[0] for c in cards)
    assert any("Recommended" in c["tags"] for c in cards)
    picked_out = cards[0]["journey"]

    r = await p.chat("first", r.thread_id, choice=1)
    # The return defaults to the same mode and class, and leaves after the arrival.
    assert r.stage == "return"
    back = [o.card["journey"] for o in r.pending.options if o.card["kind"] == "journey"]
    assert back and all(j["main_mode"] == "train" for j in back)
    assert all(j["departure"] > picked_out["arrival"] for j in back)
    assert "rechoose:return:mode" in actions(r)
    assert r.selected["outbound"].id == picked_out["id"]

    r = await p.chat("first", r.thread_id, choice=1)
    assert r.awaiting_approval and r.stage == "review"
    assert r.plan.outbound.id == picked_out["id"]
    assert r.plan.return_journey.id == back[0]["id"]
    assert_plan_invariants(r.plan)


async def test_paging_sorting_and_changing_the_mode(base_ctx):
    p = guided(base_ctx, ex(**GOA))
    r = await p.chat("Lucknow to Goa")
    r = await p.chat("step by step", r.thread_id, choice=1)
    r = await p.chat("Flight", r.thread_id, choice=option(r, "mode:outbound:flight"))
    if r.pending.options[0].card["kind"] == "class":
        r = await p.chat("Saver", r.thread_id, choice=option(r, "class:outbound:saver"))
    r = await p.chat("cheapest first", r.thread_id, choice=option(r, "sort:outbound:cheapest"))
    prices = [o.card["journey"]["total_cost"] for o in r.pending.options if o.card["kind"] == "journey"]
    assert prices == sorted(prices)

    first = [o.card["journey"]["id"] for o in r.pending.options if o.card["kind"] == "journey"]
    if any(a.startswith("more:") for a in actions(r)):
        r = await p.chat("more", r.thread_id, choice=option(r, "more:outbound"))
        more = [o.card["journey"]["id"] for o in r.pending.options if o.card["kind"] == "journey"]
        assert more and not set(more) & set(first)

    r = await p.chat("different mode", r.thread_id, choice=option(r, "rechoose:outbound:mode"))
    assert r.pending.options[0].card["kind"] == "mode"


async def test_class_named_in_words_skips_the_class_question(base_ctx):
    assert detect_class("2 people, AC 3-tier please") == "3A"
    assert detect_class("flexi fare") == "flexi"
    p = guided(base_ctx, ex(**GOA, preferred_modes=[TransportMode.TRAIN]))
    r = await p.chat("Lucknow to Goa by train in 3A")
    r = await p.chat("step by step", r.thread_id, choice=1)
    # Mode and class both came from the message: straight to the train cards.
    cards = [o.card for o in r.pending.options if o.card["kind"] == "journey"]
    assert cards, r.reply
    assert all(c["journey"]["booking_ref"]["option"] == "3A" for c in cards)
    assert "as you asked" in r.reply


async def test_a_new_date_reopens_the_journey_choice(base_ctx):
    p = guided(base_ctx, ex(**GOA), ex(start_date=dt.date(2027, 1, 16)))
    r = await p.chat("Lucknow to Goa")
    r = await p.chat("step by step", r.thread_id, choice=1)
    r = await p.chat("Flight", r.thread_id, choice=option(r, "mode:outbound:flight"))
    if r.pending.options[0].card["kind"] == "class":
        r = await p.chat("Saver", r.thread_id, choice=option(r, "class:outbound:saver"))
    r = await p.chat("first", r.thread_id, choice=1)
    r = await p.chat("first", r.thread_id, choice=1)
    assert r.awaiting_approval

    r = await p.chat("leave on the 16th instead", r.thread_id)
    # Mode and class stay; the traveller picks the new journey.
    assert r.stage == "outbound" and not r.awaiting_approval
    cards = [o.card["journey"] for o in r.pending.options if o.card["kind"] == "journey"]
    assert cards and all(c["departure"].startswith("2027-01-16") for c in cards)


async def test_mode_step_is_always_shown_with_unavailable_modes(base_ctx):
    # Kolkata-Kanyakumari trains don't run on 16 Jan: the train card says so and offers the
    # nearest days that have trains; picking one moves the trip there.
    trip = dict(origin="Kolkata", destination="Kanyakumari", start_date=dt.date(2027, 1, 16),
                end_date=dt.date(2027, 1, 20), adults=2)
    p = guided(base_ctx, ex(**trip))
    r = await p.chat("Kolkata to Kanyakumari")
    r = await p.chat("step by step", r.thread_id, choice=1)
    cards = {o.card["mode"]: o.card for o in r.pending.options if o.card["kind"] == "mode"}
    assert cards["flight"]["available"] and not cards["train"]["available"]
    assert "Sat 16 Jan" in cards["train"]["reason"]
    redates = [o for o in r.pending.options if o.card["kind"] == "redate" and o.card["mode"] == "train"]
    assert [o.card["date"] for o in redates] == ["2027-01-15", "2027-01-18"]

    r = await p.chat("trains on the 18th", r.thread_id, choice=option(r, "redate:outbound:train:2027-01-18"))
    assert r.request.start_date == dt.date(2027, 1, 18) and r.request.end_date == dt.date(2027, 1, 20)
    assert r.pending.options[0].card["kind"] == "class"
    assert all(o.card["mode"] == "train" for o in r.pending.options if o.card["kind"] == "class")


async def test_a_full_hotel_never_turns_into_no_way_back(base_ctx):
    # Reported: Delhi-Ooty over Christmas, budget far too low, every 3-4 star hotel booked.
    # The picked journeys must stay; the problem raised is the hotel or the budget, never
    # "no way back on the chosen date".
    trip = dict(origin="Delhi", destination="Ooty", start_date=dt.date(2026, 12, 25),
                end_date=dt.date(2026, 12, 28), adults=2, children=1, budget_total=15_000)
    p = guided(base_ctx, ex(**trip))
    r = await p.chat("Delhi to Ooty")
    r = await p.chat("step by step", r.thread_id, choice=1)
    modes = {o.card["mode"]: o.card for o in r.pending.options if o.card["kind"] == "mode"}
    assert modes["flight"]["available"] and modes["train"]["available"]  # trains via Mysuru
    r = await p.chat("Flight", r.thread_id, choice=option(r, "mode:outbound:flight"))
    r = await p.chat("Saver", r.thread_id, choice=option(r, "class:outbound:saver"))
    out = next(o.card["journey"] for o in r.pending.options if o.card["kind"] == "journey")
    r = await p.chat("first", r.thread_id, choice=1)
    back = next(o.card["journey"] for o in r.pending.options if o.card["kind"] == "journey")
    r = await p.chat("first", r.thread_id, choice=1)

    assert "way back" not in r.reply
    assert r.plan.outbound.id == out["id"] and r.plan.return_journey.id == back["id"]
    # A hotel is found, and the real problem, a budget the picked flights alone exceed, is
    # asked about at once (no rounds of hotel replanning first).
    assert r.plan.stay is not None
    assert r.reply.startswith("Your chosen journeys alone cost")
    assert any("budget_total" in o.patch for o in r.pending.options)
    assert not any(e.startswith("replan #") for e in r.events)


async def test_two_rooms_when_no_single_room_fits_the_group(base_ctx):
    from types import SimpleNamespace

    from app.agents.stay import StayAgent, StayRelaxation
    from app.domain.trip import Travellers, TripRequest
    from app.providers.base import SearchResult

    real = base_ctx.providers.hotels

    class FamilyRoomsGone:  # peak week: every room that sleeps three is taken
        async def search(self, query):
            return SearchResult(notes=["sold out"]) if query.rooms == 1 else await real.search(query)

    agent = StayAgent(SimpleNamespace(hotels=FamilyRoomsGone(), places=base_ctx.providers.places))
    r = TripRequest(origin_city_id="delhi", destination_city_id="ooty", start_date=dt.date(2027, 1, 15),
                    end_date=dt.date(2027, 1, 18), travellers=Travellers(adults=2, children=1))
    out = await agent.find(r, None, StayRelaxation())
    assert out.candidates and all(c.rooms == 2 for c in out.candidates)
    assert any("2 rooms" in n for n in out.notes)
