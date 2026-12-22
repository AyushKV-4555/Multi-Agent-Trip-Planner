"""Phase 3 scenarios: knowledge base, approval (interrupt/resume), partial re-planning,
long-term memory, and conversations surviving a restart (Postgres checkpointer)."""

import asyncio
import datetime as dt

import pytest

from app.agents.advisor import Advisor, AdvisorAnswer, TipDraft, TipsDraft
from app.domain.trip import DietaryPreference, TripRequest
from app.llm.base import LLMError
from app.llm.fake import ScriptedLLM
from tests.integration.helpers import assert_plan_invariants, ex, planner_with, scripted

pytestmark = pytest.mark.integration

GOA = dict(origin="Lucknow", destination="Goa", start_date=dt.date(2027, 1, 15),
           end_date=dt.date(2027, 1, 18), adults=2, budget_total=90_000)


# ------------------------------------------------------------------ knowledge base

async def test_hybrid_search_finds_exact_names_and_respects_scope(base_ctx):
    kb = base_ctx.kb
    hits = await kb.search("permit for Nathu La", ["gangtok"], k=5)
    assert hits and any("Nathu La" in p.content for p in hits)
    assert all(p.city_id in ("gangtok", "region:sikkim", None) for p in hits)

    goa = await kb.search("riptide currents swimming beach", ["goa"], k=5)
    assert any(p.doc_title == "Goa" and p.keyword_hit for p in goa)
    assert all(p.city_id != "leh" for p in goa)


async def test_advisor_cites_only_shown_passages(base_ctx):
    good = ScriptedLLM().script(AdvisorAnswer, AdvisorAnswer(
        answerable=True, answer="Indians need a permit for Nathu La [1]. Foreigners can't go [9].",
        citations=[]))
    advice = await Advisor(good, base_ctx.kb).answer("Do I need a permit for Nathu La?", ["gangtok"])
    assert advice.grounded and [s.n for s in advice.sources] == [1]
    assert "[9]" not in advice.text  # invented citation removed

    uncited = ScriptedLLM().script(AdvisorAnswer, AdvisorAnswer(
        answerable=True, answer="Sure, no permit needed.", citations=[]))
    advice = await Advisor(uncited, base_ctx.kb).answer("Do I need a permit for Nathu La?", ["gangtok"])
    assert not advice.grounded and "no permit needed" not in advice.text


async def test_advisor_falls_back_to_quoting_and_admits_ignorance(base_ctx):
    down = ScriptedLLM().script(AdvisorAnswer, LLMError("down"))
    advice = await Advisor(down, base_ctx.kb).answer("riptide swimming beach safety", ["goa"])
    assert advice.text.startswith("From the Goa") and advice.sources

    advice = await Advisor(down, base_ctx.kb).answer("zzqx vlorp", ["goa"])
    assert not advice.grounded and "rather not guess" in advice.text


async def test_tips_keep_only_supported_ones(base_ctx):
    llm = ScriptedLLM().script(TipsDraft, TipsDraft(tips=[
        TipDraft(text="Watch for riptides at some beaches.", citation=1),
        TipDraft(text="Made-up tip.", citation=99)]))
    req = TripRequest(destination_city_id="goa", start_date=dt.date(2027, 1, 15),
                      end_date=dt.date(2027, 1, 18))
    req.preferences.diet = DietaryPreference.VEGETARIAN
    tips = await Advisor(llm, base_ctx.kb).tips(req, "Goa")
    assert [t.text for t in tips] == ["Watch for riptides at some beaches."]
    assert tips[0].source.url.startswith("https://en.wikivoyage.org/")


# ------------------------------------------------------------------ approval & memory

async def test_question_while_awaiting_approval_then_approve(base_ctx):
    llm = scripted(ex(**GOA), ex(intent="question"), ex(intent="approve"))
    llm.script(AdvisorAnswer, AdvisorAnswer(answerable=True, answer="Beware of riptides [1].",
                                            citations=[1]))
    p = planner_with(base_ctx, llm)
    r1 = await p.chat("Goa from Lucknow 15-18 Jan, 2 adults, 90k", user_id="u-approve")
    assert r1.awaiting_approval and r1.trip_id and r1.status == "draft"
    assert "approve" in r1.reply.lower()

    r2 = await p.chat("is it safe to swim there?", r1.thread_id, user_id="u-approve")
    assert "riptides" in r2.reply and "Sources" in r2.reply
    assert r2.awaiting_approval, "a question must not lose the pending approval"

    r3 = await p.chat("looks good, approve", r1.thread_id, user_id="u-approve")
    # Approval books straight away (phase 4); the booking itself is tested in test_phase4.
    assert r3.status == "booked" and not r3.awaiting_approval
    assert r1.trip_id in r3.reply

    trip = await base_ctx.trips.by_thread(r1.thread_id)
    assert trip.status == "booked" and trip.approved_version == r1.plan.version
    saved = await base_ctx.trips.plan(trip.id, trip.approved_version)
    assert saved == r1.plan  # stored JSON rebuilds the exact plan

    profile = await base_ctx.profiles.get("u-approve")
    assert profile.home_city_id == "lucknow" and profile.trips_approved >= 1


async def test_returning_user_gets_saved_preferences(base_ctx):
    await base_ctx.profiles.forget("u-memory")
    first = scripted(ex(**GOA, diet="vegetarian"), ex(intent="approve"))
    p = planner_with(base_ctx, first)
    r = await p.chat("Goa from Lucknow, veg", user_id="u-memory")
    await p.chat("approve", r.thread_id, user_id="u-memory")

    # New conversation: only destination, dates and travellers are given.
    second = scripted(ex(destination="Jaipur", start_date=dt.date(2027, 1, 10),
                         end_date=dt.date(2027, 1, 13), adults=1))
    r2 = await planner_with(base_ctx, second).chat("Jaipur 10-13 Jan, solo", user_id="u-memory")
    assert r2.plan and r2.plan.request.origin_city_id == "lucknow"
    assert r2.plan.request.preferences.diet is DietaryPreference.VEGETARIAN
    assert any("saved preferences" in a for a in r2.plan.assumptions)

    assert await base_ctx.profiles.forget("u-memory")
    assert await base_ctx.profiles.get("u-memory") is None


async def test_approve_without_a_plan_is_refused(base_ctx):
    r = await planner_with(base_ctx, scripted(ex(intent="approve"))).chat("approve it")
    assert "no complete plan" in r.reply and r.status == "draft"


# ------------------------------------------------------------------ partial re-planning

async def test_cheaper_hotel_keeps_transport(base_ctx):
    p = planner_with(base_ctx, scripted(ex(**GOA), ex(adjustments=["cheaper_hotel"])))
    r1 = await p.chat("Goa trip")
    r2 = await p.chat("can we get a cheaper hotel?", r1.thread_id)
    a, b = r1.plan, r2.plan
    assert b.version == a.version + 1
    assert (b.outbound.id, b.return_journey.id) == (a.outbound.id, a.return_journey.id)
    assert b.stay.total_cost < a.stay.total_cost and b.stay.hotel.id != a.stay.hotel.id
    assert "What changed" in r2.reply and "Hotel:" in r2.reply
    assert any(e.startswith("searching: stay (keeping outbound, return)") for e in r2.events)
    assert_plan_invariants(b)


async def test_pace_change_only_rebuilds_itinerary(base_ctx):
    p = planner_with(base_ctx, scripted(ex(**GOA, pace="packed"), ex(pace="relaxed")))
    r1 = await p.chat("Goa trip, packed")
    r2 = await p.chat("actually relaxed pace", r1.thread_id)
    assert any(e.startswith("searching: none") for e in r2.events)
    assert r2.plan.stay.hotel.id == r1.plan.stay.hotel.id
    assert r2.plan.outbound.id == r1.plan.outbound.id
    n1 = sum(len(d.activities) for d in r1.plan.days)
    n2 = sum(len(d.activities) for d in r2.plan.days)
    assert n2 < n1


# ------------------------------------------------------------------ durability

def test_conversation_survives_restart(engine, base_ctx):
    """Two separate TripPlanner instances (as after a restart) share state via Postgres.
    psycopg needs a selector loop on Windows, so this runs its own event loop, with its own
    engine and context (async connections belong to the loop that created them)."""
    import httpx

    from app.db.session import make_engine, make_sessionmaker
    from app.graph.checkpoint import open_checkpointer
    from app.graph.context import build_context
    from app.graph.planner import STATE_TYPES
    from app.knowledge.embeddings import HashingEmbedder
    from tests.integration.conftest import _test_url

    url = _test_url()[0]
    settings = base_ctx.settings.model_copy(update={"checkpointer": "postgres"})

    async def scenario():
        eng = make_engine(url)
        try:
            async with httpx.AsyncClient() as http:
                ctx = await build_context(settings, make_sessionmaker(eng), base_ctx.clock, http,
                                          llm=ScriptedLLM(), embedder=HashingEmbedder(), narrate=False)
            ctx.tips = False
            async with open_checkpointer(settings, STATE_TYPES, database_url=url) as saver:
                r1 = await planner_with(ctx, scripted(ex(**GOA)), checkpointer=saver).chat("Goa trip")
                assert r1.awaiting_approval
            # "Restart": new pool, new planner, nothing shared in memory.
            async with open_checkpointer(settings, STATE_TYPES, database_url=url) as saver:
                p2 = planner_with(ctx, scripted(ex(intent="approve")), checkpointer=saver)
                r2 = await p2.chat("approve", r1.thread_id)
                assert r2.status == "booked" and r2.plan == r1.plan and r2.bookings
        finally:
            await eng.dispose()

    loop = asyncio.SelectorEventLoop()
    try:
        loop.run_until_complete(scenario())
    finally:
        loop.close()
