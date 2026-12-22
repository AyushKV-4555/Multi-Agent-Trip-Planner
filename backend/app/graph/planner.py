"""The planner graph: one conversation turn per invocation, state kept by the checkpointer.

    intake ──► respond                                   (question / greeting / off-topic)
       │
       └──► prepare ─┬─► outbound ─┐
                     ├─► return ───┤
                     ├─► stay ─────┼─► optimize ─► itinerary ─► validate ─┬─► present
                     └─► weather ──┘                                      │
                         ▲                                                ▼
                         └────────────── (automatic fix) ───────────── replan ──► ask / present

* The four searches run in parallel (a LangGraph superstep) and join at `optimize`.
* Each search node only re-runs if the replanner marked it dirty, so a hotel-only fix
  doesn't repeat transport searches.
* `replan` is bounded by settings.max_replans; after that, or when the only remaining fixes
  change what the traveller asked for, the graph asks a question with concrete options.
"""

import datetime as dt
import logging
import operator
import typing
import uuid
from typing import Annotated, Any, TypedDict

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field

from app.agents.conversation import PendingQuestion
from app.agents.intake import IntakeStatus
from app.agents.presenter import render_question
from app.agents.replanner import ACTION_LABEL, RecoveryAction, Relaxations
from app.agents.stay import StayOutcome
from app.agents.transport import TransportOutcome
from app.domain.common import Coordinates
from app.domain.plan import Issue, IssueCode, Severity, TripPlan
from app.domain.trip import TripRequest
from app.domain.weather import DailyWeather, WeatherSource
from app.graph.context import PlannerContext
from app.llm.base import Message
from app.services.costs import attraction_fee
from app.services.itinerary import ItineraryBuilder
from app.services.optimizer import Infeasible, OptimizationResult, optimize
from app.services.validator import validate

log = logging.getLogger(__name__)

ALL_DIRTY = ["outbound", "return", "stay", "weather"]


def _events(old: list[str] | None, new: list[str] | None) -> list[str]:
    """Per-turn trace. Passing None (at the start of a turn) clears it."""
    if new is None:
        return []
    return [*(old or []), *new]


class PlannerState(TypedDict, total=False):
    # conversation
    history: Annotated[list[Message], operator.add]
    user_input: str
    request: TripRequest
    travellers_confirmed: bool
    pending: PendingQuestion | None
    reply: str
    events: Annotated[list[str], _events]
    # planning
    relax: Relaxations
    dirty: list[str]
    focus: Coordinates | None
    outbound: TransportOutcome | None
    return_: TransportOutcome | None
    stays: StayOutcome | None
    weather: dict[str, DailyWeather]
    weather_notes: list[str]
    selection: OptimizationResult | None
    plan: TripPlan | None
    plan_version: int
    replans: int
    adjustments: list[str]
    unscheduled: list[str]
    activity_cost: int | None   # actual entry fees of the last itinerary (better than the estimate)
    next_step: str


class TurnResult(BaseModel):
    thread_id: str
    reply: str
    plan: TripPlan | None = None
    pending: PendingQuestion | None = None
    events: list[str] = Field(default_factory=list)


def build_graph(ctx: PlannerContext, checkpointer: Any | None = None):
    places = ctx.providers.places

    # ------------------------------------------------------------ conversation

    async def intake(state: PlannerState) -> dict:
        text = state["user_input"]
        res = await ctx.intake.handle(
            user_text=text, history=state.get("history", []),
            request=state.get("request") or TripRequest(),
            travellers_confirmed=state.get("travellers_confirmed", False),
            pending=state.get("pending"), today=ctx.clock.today())
        update: dict = {"request": res.request, "travellers_confirmed": res.travellers_confirmed,
                        "history": [("user", text)],
                        "events": [f"intake: {res.status.value}"
                                   + (f" (changed {', '.join(res.changed_fields)})"
                                      if res.changed_fields else "")]}
        if res.status is IntakeStatus.READY:
            if res.changed_fields or state.get("plan") is None:
                update.update(pending=None, relax=Relaxations(), dirty=list(ALL_DIRTY), replans=0,
                              adjustments=[], plan=None, activity_cost=None, next_step="prepare")
                return update
            update.update(reply="Your plan is above. Tell me anything you'd like to change: "
                                "dates, budget, hotel area, pace or interests.")
        else:
            update.update(pending=res.pending, reply=res.reply or "")
        update["next_step"] = "respond"
        return update

    async def respond(state: PlannerState) -> dict:
        return {"history": [("assistant", state.get("reply", ""))]}

    # ---------------------------------------------------------------- searches

    def prepare(state: PlannerState) -> dict:
        r = state["request"]
        focus = ctx.attractions.focus_point(r.destination_city_id)
        return {"focus": focus, "events": [f"searching: {', '.join(state.get('dirty', [])) or 'none'}"]}

    async def outbound(state: PlannerState) -> dict:
        if "outbound" not in state.get("dirty", []):
            return {}
        r = state["request"]
        res = await ctx.transport.find(r, "outbound", r.start_date, state["relax"].transport)
        return {"outbound": res, "events": [f"outbound: {len(res.journeys)} options"]}

    async def return_(state: PlannerState) -> dict:
        if "return" not in state.get("dirty", []):
            return {}
        r = state["request"]
        if r.one_way or r.end_date is None:
            return {"return_": TransportOutcome()}
        res = await ctx.transport.find(r, "return", r.end_date, state["relax"].transport)
        return {"return_": res, "events": [f"return: {len(res.journeys)} options"]}

    async def stay(state: PlannerState) -> dict:
        if "stay" not in state.get("dirty", []):
            return {}
        res = await ctx.stay.find(state["request"], state.get("focus"), state["relax"].stay)
        return {"stays": res, "events": [f"stay: {len(res.candidates)} hotels"]}

    async def weather(state: PlannerState) -> dict:
        if "weather" not in state.get("dirty", []):
            return {}
        r = state["request"]
        city = places.city(r.destination_city_id)
        res = await ctx.providers.weather.daily(city, r.start_date, r.end_date or r.start_date)
        return {"weather": {d.date.isoformat(): d for d in res.items}, "weather_notes": res.notes,
                "events": [f"weather: {len(res.items)} days"]}

    # --------------------------------------------------------------- decisions

    def optimize_node(state: PlannerState) -> dict:
        r = state["request"]
        city = places.city(r.destination_city_id)
        nights = max(r.nights or 0, 1)
        sights = [a for a in ctx.attractions.available_during(city.id, r.start_date,
                                                              r.end_date or r.start_date)
                  if a.must_see]
        estimate = sum(attraction_fee(a.fee, r.travellers) for a in sights[: nights * 2])
        if state.get("activity_cost") is not None and not state["relax"].fewer_paid:
            estimate = state["activity_cost"]
        elif state.get("activity_cost") is not None:
            estimate = min(estimate, state["activity_cost"])
        relax = state["relax"]
        sel = optimize(request=r, city=city,
                       outbound=(state.get("outbound") or TransportOutcome()).journeys,
                       returns=(state.get("return_") or TransportOutcome()).journeys,
                       stays=(state.get("stays") or StayOutcome()).candidates,
                       activity_estimate=estimate, prefer_cheapest=relax.cheapest)
        msg = (f"optimize: infeasible ({sel.infeasible.value})" if sel.infeasible else
               f"optimize: ₹{sel.best.costs.total:,}" + ("" if sel.within_budget else " (over budget)"))
        return {"selection": sel, "dirty": [], "events": [msg]}

    def itinerary(state: PlannerState) -> dict:
        r = state["request"]
        city = places.city(r.destination_city_id)
        sel = state["selection"]
        version = state.get("plan_version", 0) + 1
        adjustments = state.get("adjustments", [])
        base = dict(version=version, request=r, recovery_actions=adjustments,
                    assumptions=_assumptions(state, ctx), notes=_search_notes(state))
        if sel.best is None:
            best_out = _cheapest((state.get("outbound") or TransportOutcome()).journeys)
            plan = TripPlan(**base, outbound=best_out if sel.infeasible is not Infeasible.NO_OUTBOUND
                            else None,
                            stay=_first((state.get("stays") or StayOutcome()).candidates))
            return {"plan": plan, "plan_version": version, "unscheduled": [],
                    "events": ["itinerary: skipped (nothing to schedule)"]}

        b = sel.best
        weather_by_date = {dt.date.fromisoformat(k): v for k, v in (state.get("weather") or {}).items()}
        hotel = b.stay.hotel.location if b.stay else city.location
        attractions = ctx.attractions.available_during(city.id, r.start_date, r.end_date or r.start_date)
        built = ItineraryBuilder(r, city, attractions, weather_by_date, hotel,
                                 fewer_paid=state["relax"].fewer_paid).build(b.outbound, b.return_journey)
        costs = b.costs.model_copy(update={"activities": built.activity_cost})
        plan = TripPlan(**base, outbound=b.outbound, return_journey=b.return_journey, stay=b.stay,
                        days=built.days, costs=costs)
        n_acts = sum(len(d.activities) for d in built.days)
        return {"plan": plan, "plan_version": version, "unscheduled": built.unscheduled_must_see,
                "activity_cost": built.activity_cost,
                "events": [f"itinerary: {len(built.days)} days, {n_acts} items"]}

    def validate_node(state: PlannerState) -> dict:
        plan = state["plan"]
        r = plan.request
        city = places.city(r.destination_city_id)
        by_id = {a.id: a for a in ctx.attractions.for_city(city.id)}
        issues = validate(plan, city, by_id)
        if state.get("unscheduled"):
            issues.append(Issue(code=IssueCode.UNSCHEDULED_MUST_SEE, severity=Severity.INFO,
                                message="Not enough time for: " + ", ".join(state["unscheduled"])
                                + ". Add a day or pick a faster pace to fit them in."))
        sel = state.get("selection")
        if sel and sel.infeasible is Infeasible.NO_COMPATIBLE:
            issues.append(Issue(code=IssueCode.NO_RETURN, severity=Severity.ERROR,
                                message="No return journey leaves late enough after you arrive."))
        plan = plan.model_copy(update={"issues": issues})
        errs = [i.code.value for i in plan.errors]
        return {"plan": plan, "events": [f"validate: {'ok' if not errs else 'errors ' + ', '.join(errs)}"]}

    def after_validate(state: PlannerState) -> str:
        return "present" if state["plan"].is_valid else "replan"

    async def replan(state: PlannerState) -> dict:
        plan, attempts = state["plan"], state.get("replans", 0)
        out = await ctx.replanner.decide(plan, state["relax"], attempts, ctx.settings.max_replans,
                                         state.get("selection"))
        if out.action is RecoveryAction.ASK_USER:
            if out.question is None:
                return {"next_step": "present",
                        "events": ["replan: no fix left; presenting best effort"]}
            return {"pending": out.question, "reply": render_question(out.question),
                    "next_step": "respond", "events": ["replan: asking the traveller"]}
        note = out.reason if out.reason != ACTION_LABEL[out.action] else f"I {ACTION_LABEL[out.action]}."
        return {"relax": out.relax, "dirty": sorted(out.dirty), "replans": attempts + 1,
                "adjustments": [*state.get("adjustments", []), note], "next_step": "prepare",
                "events": [f"replan #{attempts + 1}: {out.action.value}"]}

    def route(state: PlannerState) -> str:
        return state["next_step"]

    async def present(state: PlannerState) -> dict:
        plan = state["plan"]
        reply = await ctx.presenter.present(plan, use_llm=ctx.narrate)
        return {"reply": reply, "pending": None, "history": [("assistant", _history_note(plan))]}

    g = StateGraph(PlannerState)
    g.add_node("intake", intake)
    g.add_node("respond", respond)
    g.add_node("prepare", prepare)
    g.add_node("outbound", outbound)
    g.add_node("return", return_)
    g.add_node("stay", stay)
    g.add_node("weather", weather)
    g.add_node("optimize", optimize_node)
    g.add_node("itinerary", itinerary)
    g.add_node("validate", validate_node)
    g.add_node("replan", replan)
    g.add_node("present", present)

    g.add_edge(START, "intake")
    g.add_conditional_edges("intake", route, ["prepare", "respond"])
    g.add_edge("respond", END)
    for branch in ("outbound", "return", "stay", "weather"):
        g.add_edge("prepare", branch)
    g.add_edge(["outbound", "return", "stay", "weather"], "optimize")
    g.add_edge("optimize", "itinerary")
    g.add_edge("itinerary", "validate")
    g.add_conditional_edges("validate", after_validate, ["present", "replan"])
    g.add_conditional_edges("replan", route, ["prepare", "respond", "present"])
    g.add_edge("present", END)
    return g.compile(checkpointer=checkpointer)


# ------------------------------------------------------------------ helpers

def _cheapest(journeys):
    return min(journeys, key=lambda j: j.total_cost) if journeys else None


def _first(items):
    return items[0] if items else None


def _assumptions(state: PlannerState, ctx: PlannerContext) -> list[str]:
    r = state["request"]
    out = ["Food and local transport are estimated from the city's cost level and your travel style.",
           "Prices are live quotes at planning time and can change until booked."]
    days = list((state.get("weather") or {}).values())
    notes = state.get("weather_notes") or []
    if notes:
        out += notes
    elif any(d.source is WeatherSource.CLIMATE_NORMAL for d in days):
        out.append("Weather beyond the 16-day forecast uses long-term averages for the month.")
    if r.travellers.children:
        out.append("Children are charged about half the adult entry fee.")
    return out


NOISY_NOTES = ("No direct flights are scheduled between", "No bookable flights found")


def _search_notes(state: PlannerState) -> list[str]:
    """Provider notes worth telling the traveller (why an option is missing), deduplicated."""
    notes: list[str] = []
    for key in ("outbound", "return_", "stays"):
        res = state.get(key)
        if res is not None:
            notes += res.notes
    out, seen = [], set()
    for n in notes:
        text = n.split(": ", 1)[1] if n.split(": ", 1)[0].startswith(("Flights ", "Trains ")) else n
        text = text.removeprefix("Buses: ")
        if text.startswith(NOISY_NOTES):
            continue  # true for most gateway pairs we probe; not informative
        if text not in seen:
            seen.add(text)
            out.append(text)
    return out[:5]


def _history_note(plan: TripPlan) -> str:
    """Compact memory of what was proposed, so follow-ups ("cheaper hotel?") have context."""
    parts = [f"Proposed plan v{plan.version}: total ₹{plan.costs.total:,}"]
    if plan.outbound:
        parts.append(f"there by {plan.outbound.summary}")
    if plan.stay:
        h = plan.stay.hotel
        parts.append(f"stay at {h.name} ({h.stars}★, {h.area_name})")
    return "; ".join(parts) + "."


STATE_TYPES = [TripRequest, PendingQuestion, Relaxations, TransportOutcome, StayOutcome, TripPlan,
               OptimizationResult, DailyWeather, Coordinates]


def _reachable_types(roots: list[type]) -> set[tuple[str, str]]:
    """Our own model/enum classes reachable from the state types, for the deserialisation allowlist."""
    seen: set[type] = set()

    def walk(tp: Any) -> None:
        for arg in typing.get_args(tp):
            walk(arg)
        if not isinstance(tp, type) or tp in seen or not tp.__module__.startswith("app."):
            return
        seen.add(tp)
        if issubclass(tp, BaseModel):
            for f in tp.model_fields.values():
                walk(f.annotation)

    for r in roots:
        walk(r)
    return {(t.__module__, t.__name__) for t in seen}


def make_checkpointer() -> InMemorySaver:
    """In-memory for phase 2 (Postgres in phase 3). The serializer only revives our own state
    types (an explicit allowlist), never arbitrary classes named in a checkpoint."""
    allowed = sorted(_reachable_types(STATE_TYPES))
    return InMemorySaver(serde=JsonPlusSerializer(allowed_msgpack_modules=allowed))


class TripPlanner:
    """Facade used by the CLI (and later the API): one call per user message."""

    def __init__(self, ctx: PlannerContext, checkpointer: Any | None = None) -> None:
        self.ctx = ctx
        self.graph = build_graph(ctx, checkpointer or make_checkpointer())

    async def chat(self, text: str, thread_id: str | None = None) -> TurnResult:
        thread_id = thread_id or uuid.uuid4().hex
        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}
        state = await self.graph.ainvoke(
            {"user_input": text, "events": None, "reply": None}, config)
        return TurnResult(thread_id=thread_id, reply=state.get("reply") or "",
                          plan=state.get("plan"), pending=state.get("pending"),
                          events=state.get("events") or [])
