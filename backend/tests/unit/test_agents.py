"""Unit tests for agent logic that doesn't need the database."""

import datetime as dt

import pytest

from app.agents.intake import TripDetailsExtraction, repair_year
from app.agents.presenter import is_grounded
from app.agents.replanner import (
    ACTION_DIRTY,
    RecoveryAction,
    RecoveryDecision,
    Relaxations,
    Replanner,
    applicable_actions,
    apply_action,
)
from app.agents.transport import _is_night_drive
from app.domain.common import TransportMode
from app.domain.plan import CostBreakdown, Issue, IssueCode, Leg, Severity, TripPlan
from app.domain.trip import Preferences, TravelStyle, TripRequest
from app.graph.planner import STATE_TYPES, _events, _reachable_types
from app.llm.base import LLMError
from app.llm.fake import ScriptedLLM
from app.services.clock import IST

TODAY = dt.date(2026, 12, 22)


# ------------------------------------------------------------------- intake

@pytest.mark.parametrize("date, text, expected", [
    (dt.date(2026, 1, 15), "from 15 Jan", dt.date(2027, 1, 15)),   # model got the year wrong
    (dt.date(2026, 1, 15), "15 Jan 2026", dt.date(2026, 1, 15)),   # user said the year: keep
    (dt.date(2027, 3, 1), "1 March", dt.date(2027, 3, 1)),         # already in the future
    (None, "whenever", None),
])
def test_repair_year(date, text, expected):
    assert repair_year(date, text, TODAY) == expected


def test_extraction_accepts_null_lists():
    # Groq models send null for "not mentioned"; the schema must accept it and normalise.
    ex = TripDetailsExtraction(intent="plan_trip", interests=None, avoid_modes=None)
    assert ex.interests == [] and ex.avoid_modes == [] and ex.hotel_area_tags == []


# ---------------------------------------------------------------- replanner

def _request(**prefs) -> TripRequest:
    return TripRequest(origin_city_id="del", destination_city_id="goa",
                       start_date=dt.date(2027, 1, 15), end_date=dt.date(2027, 1, 18),
                       budget_total=40_000, preferences=Preferences(**prefs))


def _err(code: IssueCode) -> Issue:
    return Issue(code=code, severity=Severity.ERROR, message=code.value)


def test_applicable_actions_depend_on_issues_and_history():
    r = _request()
    over = [_err(IssueCode.OVER_BUDGET)]
    acts = applicable_actions(over, Relaxations(), r)
    assert RecoveryAction.CHEAPEST_COMBINATION in acts
    assert RecoveryAction.DROP_AREA_PREFERENCE not in acts  # no area preference to drop

    relaxed = apply_action(RecoveryAction.CHEAPEST_COMBINATION, Relaxations())
    assert RecoveryAction.CHEAPEST_COMBINATION not in applicable_actions(over, relaxed, r)

    no_transport = applicable_actions([_err(IssueCode.NO_OUTBOUND)], Relaxations(), r)
    assert no_transport == [RecoveryAction.NEARBY_GATEWAYS, RecoveryAction.ACCEPT_WAITLIST]


def test_actions_eventually_run_out():
    r = _request(hotel_area_tags=["beach"])
    issues = [_err(IssueCode.OVER_BUDGET), _err(IssueCode.NO_STAY)]
    relax = Relaxations()
    for _ in range(20):
        acts = applicable_actions(issues, relax, r)
        if not acts:
            break
        relax = apply_action(acts[0], relax)
    assert applicable_actions(issues, relax, r) == []
    assert len(relax.applied) == len(set(relax.applied))


def test_apply_action_marks_relaxations():
    r = apply_action(RecoveryAction.WIDEN_HOTEL_STARS, Relaxations())
    assert r.stay.stars_down == 1 and ACTION_DIRTY[RecoveryAction.WIDEN_HOTEL_STARS] == {"stay"}
    r = apply_action(RecoveryAction.ACCEPT_WAITLIST, r)
    assert r.transport.min_confirm_probability == 0.5
    assert r.applied == [RecoveryAction.WIDEN_HOTEL_STARS, RecoveryAction.ACCEPT_WAITLIST]


class _Clock:
    def today(self):
        return TODAY

    def now(self):
        return dt.datetime.combine(TODAY, dt.time(9), tzinfo=IST)


def _over_budget_plan() -> TripPlan:
    return TripPlan(request=_request(style=TravelStyle.COMFORT),
                    costs=CostBreakdown(outbound=30_000, budget=40_000, daily_expenses=20_000),
                    issues=[_err(IssueCode.OVER_BUDGET)])


@pytest.mark.parametrize("response", [
    LLMError("down"),
    RecoveryDecision(action="book_private_jet", reason="?"),   # outside the allowed set
])
async def test_supervisor_falls_back_to_fixed_order(response):
    llm = ScriptedLLM().script(RecoveryDecision, response)
    out = await Replanner(llm, transport=None, clock=_Clock()).decide(
        _over_budget_plan(), Relaxations(), attempts=0, max_attempts=3, selection=None)
    assert out.action is RecoveryAction.CHEAPEST_COMBINATION  # first applicable fix


async def test_supervisor_uses_llm_choice():
    llm = ScriptedLLM().script(RecoveryDecision, RecoveryDecision(
        action="Fewer_Paid_Activities ", reason="Free beaches are the highlight anyway."))
    out = await Replanner(llm, transport=None, clock=_Clock()).decide(
        _over_budget_plan(), Relaxations(), attempts=0, max_attempts=3, selection=None)
    assert out.action is RecoveryAction.FEWER_PAID_ACTIVITIES
    assert out.reason.startswith("Free beaches")


async def test_budget_question_after_max_attempts():
    out = await Replanner(ScriptedLLM(), transport=None, clock=_Clock()).decide(
        _over_budget_plan(), Relaxations(), attempts=3, max_attempts=3, selection=None)
    assert out.action is RecoveryAction.ASK_USER
    labels = [o.label for o in out.question.options]
    assert labels[0] == "Increase the budget to ₹50,000"
    assert any("Shorten" in x for x in labels) and any("budget travel style" in x for x in labels)
    assert "₹10,000 over" in out.question.text


# ---------------------------------------------------------------- misc

def _cab(dep_h: int, minutes: int) -> Leg:
    dep = dt.datetime(2027, 1, 20, dep_h, 0, tzinfo=IST)
    return Leg(mode=TransportMode.CAB, origin="a", destination="b", departure=dep,
               arrival=dep + dt.timedelta(minutes=minutes), cost=1000, carrier="Taxi")


def test_night_drive_detection():
    assert _is_night_drive(_cab(20, 420))          # 20:00 -> 03:00
    assert not _is_night_drive(_cab(9, 420))       # daytime
    assert not _is_night_drive(_cab(23, 40))       # short hop to the airport


def test_grounding_check_rejects_invented_numbers():
    plan = TripPlan(request=_request(), costs=CostBreakdown(outbound=9_000, budget=40_000))
    rendered = "**Getting there:** 06:10 → 08:40 · ₹9,000"
    assert is_grounded("Total ₹9,000, flight at 06:10.", plan, rendered)
    assert not is_grounded("Only ₹5,000 all in!", plan, rendered)
    assert not is_grounded("Your flight leaves at 7:30.", plan, rendered)


def test_checkpoint_allowlist_covers_nested_types():
    names = {n for _, n in _reachable_types(STATE_TYPES)}
    assert {"TripPlan", "Journey", "Leg", "IssueCode", "WeatherCondition", "PropertyType"} <= names


def test_events_reducer_resets_each_turn():
    assert _events(["a"], ["b"]) == ["a", "b"]
    assert _events(["a", "b"], None) == []
