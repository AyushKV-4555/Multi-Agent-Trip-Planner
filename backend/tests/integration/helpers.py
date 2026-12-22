"""Shared helpers for conversation tests: scripted LLM responses and plan invariants."""

from langgraph.checkpoint.memory import InMemorySaver

from app.agents.intake import TripDetailsExtraction
from app.agents.replanner import RecoveryDecision
from app.domain.plan import ActivityKind, TripPlan
from app.graph.checkpoint import make_serde
from app.graph.context import PlannerContext
from app.graph.planner import STATE_TYPES, TripPlanner
from app.llm.base import LLMError
from app.llm.fake import ScriptedLLM


def ex(**kw) -> TripDetailsExtraction:
    return TripDetailsExtraction(intent=kw.pop("intent", "plan_trip"), **kw)


def scripted(*extractions, decision=None) -> ScriptedLLM:
    llm = ScriptedLLM()
    llm.script(TripDetailsExtraction, *extractions)
    llm.script(RecoveryDecision, decision or LLMError("supervisor offline: use fallback order"))
    return llm


def planner_with(base: PlannerContext, llm: ScriptedLLM, checkpointer=None) -> TripPlanner:
    return TripPlanner(base.with_llm(llm), checkpointer or InMemorySaver(serde=make_serde(STATE_TYPES)))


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
