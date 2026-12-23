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
