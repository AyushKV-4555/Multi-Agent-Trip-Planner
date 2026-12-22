"""Unit tests for phase 3 logic: chunking, retrieval helpers, partial re-planning, persistence."""

import datetime as dt

from app.agents.intake import Adjustment, TripDetailsExtraction
from app.domain.common import TransportMode
from app.domain.plan import CostBreakdown, Journey, Leg, TripPlan
from app.domain.trip import TripRequest
from app.graph.changes import SEARCHES, constraints_for, dirty_for, pins_for
from app.graph.checkpoint import make_serde
from app.graph.planner import STATE_TYPES
from app.knowledge.embeddings import HashingEmbedder
from app.knowledge.index import (
    REGION_PAGES,
    build_chunks,
    chunk_section,
    load_guides,
    scope_ids,
)
from app.knowledge.retriever import or_tsquery
from app.services.clock import IST
from app.services.plan_diff import diff_plans

# ------------------------------------------------------------------ knowledge


def test_guides_are_attributed_and_cover_every_city():
    g = load_guides()
    assert g["source"] == "Wikivoyage" and "CC BY-SA" in g["license"]
    cities = {p["city_id"] for p in g["pages"] if p["city_id"]}
    assert len(cities) == 44
    assert all(p["revid"] and p["url"].startswith("https://en.wikivoyage.org/") for p in g["pages"])


def test_chunks_respect_size_and_paragraphs():
    text = "\n".join(f"Paragraph {i}. " + "word " * 60 for i in range(12))
    chunks = chunk_section(text)
    assert len(chunks) > 3
    assert all(len(c) <= 1000 for c in chunks)
    assert all(c.startswith("Paragraph") for c in chunks)  # never cut mid-paragraph here


def test_long_paragraph_is_split_on_sentences():
    para = " ".join(f"Sentence number {i} is here." for i in range(80))
    chunks = chunk_section(para)
    assert len(chunks) > 1 and all(c.endswith(".") for c in chunks)


def test_region_pages_are_scoped_to_their_cities():
    chunks = build_chunks(load_guides(), {"leh"})
    scopes = {c.city_id for c in chunks}
    assert scopes == {"leh", REGION_PAGES["Ladakh"][0], None}
    assert "region:kerala" not in scopes
    assert scope_ids(["leh"]) == ["leh", "region:ladakh"]
    assert all(c.url.startswith("https://") for c in chunks)


def test_or_tsquery_and_hashing_embedder():
    assert or_tsquery("Do I need a permit for Nathu La?") == "do | need | permit | for | nathu | la"
    assert or_tsquery("??") is None
    e = HashingEmbedder()
    a, b = e._vec("permit for Nathu La"), e._vec("permit for Nathu La")
    assert a == b and abs(sum(x * x for x in a) - 1) < 1e-9 and len(a) == 384


# ------------------------------------------------------------------ partial re-planning


def _journey(jid: str, direction: str, cost: int, hours: int) -> Journey:
    dep = dt.datetime(2027, 1, 15, 8, tzinfo=IST)
    leg = Leg(mode=TransportMode.FLIGHT, origin="A", destination="B", departure=dep,
              arrival=dep + dt.timedelta(hours=hours), cost=cost, carrier="X 1")
    return Journey(id=jid, direction=direction, legs=(leg,), total_cost=cost,
                   main_mode=TransportMode.FLIGHT, summary=f"Flight: X 1 ({jid})")


def _plan(**kw) -> TripPlan:
    req = TripRequest(origin_city_id="lucknow", destination_city_id="goa",
                      start_date=dt.date(2027, 1, 15), end_date=dt.date(2027, 1, 18), budget_total=60_000)
    return TripPlan(request=req, outbound=_journey("o1", "outbound", 9000, 3),
                    return_journey=_journey("r1", "return", 8000, 3),
                    costs=CostBreakdown(outbound=9000, return_=8000, budget=60_000), **kw)


def test_dirty_sets_follow_what_changed():
    assert dirty_for(["preferences.pace"], []) == set()
    assert dirty_for(["preferences.hotel_area_tags"], []) == {"stay"}
    assert dirty_for(["start_date"], []) == {"outbound", "stay", "weather", "guide"}
    assert dirty_for([], [Adjustment.CHEAPER_TRANSPORT]) == {"outbound", "return"}
    assert dirty_for(["something_new"], []) == set(SEARCHES)  # unknown: redo everything


def test_pins_keep_untouched_parts_unless_budget_changed():
    plan = _plan()
    assert pins_for(plan, {"stay"}, ["preferences.hotel_area_tags"]) == {"outbound": "o1", "return": "r1"}
    assert pins_for(plan, set(), ["budget_total"]) == {}


def test_relative_constraints_from_current_plan():
    plan = _plan()
    relax = constraints_for([Adjustment.CHEAPER_TRANSPORT, Adjustment.FASTER_TRANSPORT], plan)
    assert relax.transport.max_cost == {"outbound": 9000, "return": 8000}
    assert relax.transport.max_minutes == {"outbound": 180, "return": 180}


def test_plan_diff_reads_like_a_changelog():
    old = _plan()
    new = old.model_copy(update={"outbound": _journey("o2", "outbound", 7000, 2),
                                 "costs": old.costs.model_copy(update={"outbound": 7000})})
    changes = diff_plans(old, new)
    assert any(c.startswith("Getting there:") for c in changes)
    assert "Total: ₹17,000 → ₹15,000 (−₹2,000)" in changes
    assert diff_plans(old, old) == []


def test_extraction_accepts_adjustments():
    ex = TripDetailsExtraction(intent="plan_trip", adjustments=["cheaper_hotel"])
    assert ex.adjustments == [Adjustment.CHEAPER_HOTEL]


# ------------------------------------------------------------------ persistence


def test_models_rebuild_from_their_own_dump():
    plan = _plan()
    assert TripPlan.model_validate(plan.model_dump(mode="json")) == plan


def test_checkpoint_round_trip_keeps_nested_models():
    # LangGraph revives Pydantic models without validation; nested ones came back as dicts.
    serde = make_serde(STATE_TYPES)
    plan = _plan()
    out = serde.loads_typed(serde.dumps_typed({"presented": plan}))["presented"]
    assert isinstance(out.costs, CostBreakdown) and out.costs.total == 17_000
    assert isinstance(out.outbound.legs[0], Leg)
    assert out == plan
