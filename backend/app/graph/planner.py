"""The planner graph: one conversation turn per invocation, state kept by the checkpointer.

  START ─┬─► disrupt (supplier event: delay / cancellation / overbooking) ─► respond
         └─► load_profile ─► intake ─┬─► respond ─────────────► END, or back to await_approval
                          ├─► advise (RAG answer) ─► respond
                          ├─► finalize (approve) ─► book (saga) ─► respond
                          ├─► cancel (refund quote, asks to confirm) ─► respond
                          ├─► action (an option the traveller picked) ─► book / prepare / respond
                          ├─► choose (guided booking: mode, class, journey) ─► respond / prepare
                          └─► prepare ─┬─► outbound ─┐
                                       ├─► return ───┤
                                       ├─► stay ─────┼─► optimize ─► itinerary ─► validate
                                       ├─► weather ──┤                               │
                                       └─► guide ────┘               ┌── ok ─────────┴── errors ──┐
                                           ▲                         ▼                            ▼
                                           │          present ─► await_approval (interrupt)    replan
                                           └──────────── automatic fix ─────────────────────────┘ │
                                                                                     ask with options

* The five branches run in parallel and join at `optimize`; each runs only if marked dirty.
* A change to an existing plan re-runs only what it affects and pins the rest (graph/changes.py).
* `await_approval` pauses the run with `interrupt()`. The next message resumes it: approval,
  a question, or a change. Nothing is booked or charged before this approval.
* Booking and cancellation outcomes that need a decision come back as options whose `action`
  the `action` node executes (accept a new price, retry, re-plan around a sold-out item,
  confirm a cancellation, take a replacement train...).
* `replan` is bounded by settings.max_replans; afterwards the traveller gets options.
* Guided booking (settings.guided_planning): once the details are complete the traveller picks
  "choose each step" or "plan everything". Step by step, `choose` asks the travel mode, class
  and journey for each direction (app/agents/guided.py); the picks are pinned, so the rest of the
  pipeline plans around them and the replanner never swaps them.
"""

import datetime as dt
import logging
import operator
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal, TypedDict

from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from pydantic import BaseModel, Field

from app.agents.advisor import render_advice
from app.agents.conversation import PendingKind, PendingQuestion
from app.agents.guided import CLASS_INFO as GUIDED_CLASSES
from app.agents.guided import MODE_INFO as GUIDED_MODES
from app.agents.guided import (
    PLURAL,
    Alternatives,
    Guided,
    class_question,
    classes_available,
    detect_class,
    journey_question,
    mode_question,
    modes_available,
    plan_mode_question,
    redate_option,
    search_key,
)
from app.agents.intake import IntakeStatus
from app.agents.presenter import render_question
from app.agents.replanner import ACTION_LABEL, RecoveryAction, Relaxations
from app.agents.stay import StayOutcome
from app.agents.transport import TransportOutcome, TransportRelaxation
from app.booking.disruptions import Assessment
from app.booking.render import (
    booking_question,
    cancel_question,
    disruption_question,
    render_assessment,
    render_booking,
    render_items,
    render_refund,
)
from app.booking.service import journey_bookable, stay_bookable
from app.domain.booking import BookingItem, BookingOutcomeKind, Disruption, DisruptionKind
from app.domain.common import Coordinates, TransportMode
from app.domain.guide import GuideTip
from app.domain.plan import Issue, IssueCode, Journey, Severity, TripPlan
from app.domain.trip import Preferences, TripRequest
from app.domain.weather import DailyWeather, WeatherSource
from app.graph.changes import SEARCHES, constraints_for, dirty_for, pins_for
from app.graph.checkpoint import reachable_types
from app.graph.context import PlannerContext
from app.guardrails.text import INJECTION_REPLY, screen_input, scrub_output
from app.llm.base import Message
from app.llm.usage import track
from app.observability import langchain_callbacks, trace_metadata
from app.services.costs import attraction_fee
from app.services.itinerary import ItineraryBuilder
from app.services.optimizer import Infeasible, OptimizationResult, optimize
from app.services.plan_diff import diff_plans
from app.services.validator import validate

log = logging.getLogger(__name__)

APPROVAL_PROMPT = ("Reply **approve** to save this plan, ask me anything about the trip, "
                   "or tell me what to change.")


def _events(old: list[str] | None, new: list[str] | None) -> list[str]:
    """Per-turn trace. Passing None (at the start of a turn) clears it."""
    if new is None:
        return []
    return [*(old or []), *new]


class PlannerState(TypedDict, total=False):
    # conversation
    history: Annotated[list[Message], operator.add]
    user_input: str
    user_id: str | None
    request: TripRequest
    travellers_confirmed: bool
    pending: PendingQuestion | None
    reply: str | None
    brief: str | None           # reply without the rendered plan, for UIs with a plan panel
    changes: list[str]          # what the last new plan version changed
    events: Annotated[list[str], _events]
    profile_note: str | None
    question_cities: list[str]
    choice: int | None          # an option card clicked this turn (no model call needed)
    guided: Guided              # step-by-step booking progress
    # planning
    relax: Relaxations
    dirty: list[str]
    pins: dict[str, str]
    focus: Coordinates | None
    outbound: TransportOutcome | None
    return_: TransportOutcome | None
    stays: StayOutcome | None
    weather: dict[str, DailyWeather]
    weather_notes: list[str]
    tips: list[GuideTip]
    selection: OptimizationResult | None
    plan: TripPlan | None
    replans: int
    adjustments: list[str]
    unscheduled: list[str]
    activity_cost: int | None   # actual entry fees of the last itinerary (better than the estimate)
    # lifecycle
    presented: TripPlan | None  # last plan shown to the traveller
    trip_id: str | None
    status: str                 # draft | approved | booked | cancelled
    awaiting_approval: bool
    next_step: str
    # booking
    bookings: list[BookingItem]
    action: str | None
    accept_total: int | None
    cancel_parts: list[str]
    event: Disruption | None
    disruption: Assessment | None


class Progress(BaseModel):
    """A graph step starting or finishing, streamed while a turn runs. Start events let the UI
    show what is running right now (parallel searches start together); events come on finish."""
    node: str
    label: str
    state: Literal["started", "done"] = "done"
    events: list[str] = Field(default_factory=list)


NODE_LABELS = {
    "load_profile": "Loading your preferences", "intake": "Understanding your request",
    "advise": "Checking the travel guides", "prepare": "Starting the searches",
    "outbound": "Searching journeys there", "return": "Searching journeys back",
    "stay": "Searching hotels", "weather": "Checking the weather", "guide": "Finding local tips",
    "optimize": "Choosing the best combination", "itinerary": "Building the day-by-day plan",
    "validate": "Checking the plan", "replan": "Fixing a problem", "present": "Writing it up",
    "finalize": "Saving your approval", "book": "Booking with suppliers",
    "cancel": "Working out refunds", "action": "Carrying out your choice",
    "disrupt": "Assessing the disruption", "respond": "Replying",
    "await_approval": "Waiting for your approval", "choose": "Finding journeys for you",
}
TRANSPORT = {"outbound", "return"}
# Every class, and the third-nearest airport/station too: show everything that exists.
GUIDED_SEARCH = TransportRelaxation(all_classes=True, max_options=200, nearby_gateways=True)
ALT_DAYS = (1, -1, 2, -2, 3, -3)  # dates tried when a mode has nothing on the chosen day


class TurnResult(BaseModel):
    thread_id: str
    reply: str
    brief: str | None = None
    changes: list[str] = Field(default_factory=list)
    plan: TripPlan | None = None
    pending: PendingQuestion | None = None
    trip_id: str | None = None
    status: str = "draft"
    awaiting_approval: bool = False
    bookings: list[BookingItem] = Field(default_factory=list)
    events: list[str] = Field(default_factory=list)
    usage: dict = Field(default_factory=dict, description="LLM calls, tokens and time this turn")
    stage: str = Field("details", description="Booking step: details, plan_mode, outbound, "
                       "return, review, booked")
    selected: dict[str, Journey] = Field(default_factory=dict,
                                         description="Journeys the traveller picked, by direction")
    request: TripRequest | None = None
    route: str | None = Field(None, description="e.g. 'Mumbai → Goa', once both cities are known")
    notices: list[str] = Field(default_factory=list, description="Guardrail notes for the user")


def build_graph(ctx: PlannerContext, checkpointer: Any | None = None):
    places = ctx.providers.places

    # ------------------------------------------------------------ conversation

    async def load_profile(state: PlannerState, config: RunnableConfig) -> dict:
        """Long-term memory: a returning traveller's usual preferences seed a new trip."""
        user_id = config["configurable"].get("user_id")
        if state.get("request") is not None or not user_id:
            return {"user_id": user_id}
        profile = await ctx.profiles.get(user_id)
        if profile is None or profile.is_empty:
            return {"user_id": user_id}
        prefs = Preferences(**{k: v for k, v in {
            "diet": profile.diet, "style": profile.style, "pace": profile.pace,
            "avoid_modes": profile.avoid_modes}.items() if v})
        request = TripRequest(origin_city_id=profile.home_city_id, preferences=prefs)
        bits = []
        if profile.home_city_id:
            bits.append(f"starting from {places.city(profile.home_city_id).name}")
        if profile.diet:
            bits.append(profile.diet.value)
        if profile.style:
            bits.append(f"{profile.style.value} style")
        if profile.avoid_modes:
            bits.append("no " + "/".join(m.value for m in profile.avoid_modes))
        note = ("Using your saved preferences: " + ", ".join(bits) + ". Tell me if anything is different."
                if bits else None)
        return {"user_id": user_id, "request": request, "profile_note": note,
                "events": ["memory: loaded saved preferences"]}

    async def intake(state: PlannerState) -> dict:
        text = state["user_input"]
        plan = state.get("presented")
        res = await ctx.intake.handle(
            user_text=text, history=state.get("history", []),
            request=state.get("request") or TripRequest(),
            travellers_confirmed=state.get("travellers_confirmed", False),
            pending=state.get("pending"), today=ctx.clock.today(), has_plan=plan is not None,
            choice=state.get("choice"))
        changes = res.changed_fields + [a.value for a in res.adjustments]
        update: dict = {"request": res.request, "travellers_confirmed": res.travellers_confirmed,
                        "history": [("user", text)],
                        "events": [f"intake: {res.status.value}"
                                   + (f" (changed {', '.join(changes)})" if changes else "")]}

        if res.status is IntakeStatus.QUESTION:
            return {**update, "next_step": "advise", "question_cities": res.question_city_ids}
        if res.status is IntakeStatus.ACTION:
            return {**update, "next_step": "action", "action": res.action, "pending": None}
        if res.status is IntakeStatus.CANCEL:
            return {**update, "next_step": "cancel", "cancel_parts": res.cancel_parts}
        status = state.get("status")
        if status in ("booked", "cancelled") and res.status in (IntakeStatus.APPROVE, IntakeStatus.READY):
            reply = (BOOKED_NOTE if status == "booked" else
                     "This trip was cancelled. Start a new conversation to plan another one.")
            return {**update, "request": state.get("request"), "reply": reply, "next_step": "respond"}
        if res.status is IntakeStatus.APPROVE:
            return {**update, "next_step": "finalize"}
        if res.status is not IntakeStatus.READY:
            return {**update, "pending": res.pending, "reply": res.reply or "", "next_step": "respond"}

        if not changes and state.get("plan") is not None:
            reply = ("Your plan is above. " + APPROVAL_PROMPT if state.get("awaiting_approval") else
                     "Tell me what you'd like to change: dates, budget, hotel, transport or pace.")
            return {**update, "next_step": "respond", "reply": reply}

        base = {"pending": None, "replans": 0, "adjustments": [], "activity_cost": None,
                "awaiting_approval": False, "next_step": "prepare"}
        current = state.get("plan")
        g = (state.get("guided") or Guided()).model_copy(deep=True)
        if cls := detect_class(text):
            g.wanted_class = cls
        fresh = current is None or current.outbound is None or "destination_city_id" in res.changed_fields
        if ctx.settings.guided_planning and fresh and g.mode is None:
            # Details complete: ask how to plan before searching anything.
            q = plan_mode_question(_trip_summary(res.request, places))
            return {**update, "guided": g, "pending": q, "next_step": "respond",
                    "reply": render_question(q)}
        if g.active and fresh:
            if "destination_city_id" in res.changed_fields:
                g = Guided(mode="guided", wanted_class=g.wanted_class)
            return {**update, **base, "guided": g, "relax": Relaxations(), "next_step": "choose",
                    "dirty": sorted(set(SEARCHES) - TRANSPORT)}
        if fresh:
            return {**update, **base, "relax": Relaxations(), "dirty": list(SEARCHES), "pins": {}}
        # Partial re-plan against the plan on the table (presented or just proposed).
        dirty = dirty_for(res.changed_fields, res.adjustments)
        relax = constraints_for(res.adjustments, current)
        pins = pins_for(current, dirty, res.changed_fields)
        if g.active and dirty & TRANSPORT:
            # The traveller picks the new journeys too; the rest re-runs once they have.
            g.reset("outbound" if "outbound" in dirty else "return")
            return {**update, **base, "guided": g, "relax": relax, "next_step": "choose",
                    "dirty": sorted(dirty - TRANSPORT)}
        return {**update, **base, "relax": relax, "dirty": sorted(dirty), "pins": pins}

    async def advise(state: PlannerState) -> dict:
        cities = state.get("question_cities") or (
            [state["request"].destination_city_id] if state.get("request") and
            state["request"].destination_city_id else [])
        advice = await ctx.advisor.answer(state["user_input"], cities, state.get("history", []))
        return {"reply": render_advice(advice),
                "events": [f"advisor: {len(advice.sources)} sources"
                           + ("" if advice.grounded else " (not in guides)")]}

    async def respond(state: PlannerState) -> dict:
        return {"history": [("assistant", state.get("reply") or "")]}

    def after_respond(state: PlannerState) -> str:
        return "await_approval" if state.get("awaiting_approval") and not state.get("pending") else END

    async def finalize(state: PlannerState, config: RunnableConfig) -> dict:
        plan = state.get("presented")
        if plan is None or not plan.is_valid:
            reply = "There's no complete plan to approve yet. Tell me about your trip first."
            return {"reply": reply, "next_step": "respond"}
        thread_id = config["configurable"]["thread_id"]
        trip = await ctx.trips.approve(thread_id, plan.version)
        learned = ""
        if state.get("user_id"):
            await ctx.profiles.learn_from(state["user_id"], plan.request)
            learned = " I'll remember your preferences for next time."
        reply = f"✅ Approved plan v{plan.version} of trip **{trip.id}**.{learned}"
        return {"reply": reply, "status": "approved", "awaiting_approval": False, "trip_id": trip.id,
                "accept_total": None, "next_step": "book",
                "events": [f"approved {trip.id} v{plan.version}"]}

    # ----------------------------------------------------------------- booking

    async def book(state: PlannerState) -> dict:
        """Run the booking saga for the approved plan."""
        plan, trip_id = state["presented"], state["trip_id"]
        outcome = await ctx.booking.book(trip_id, plan, accept_total=state.get("accept_total"))
        question = booking_question(outcome)
        text = render_booking(trip_id, outcome, plan)
        if question:
            text += "\n\n" + render_question(question)
        lead = state.get("reply") if state.get("next_step") == "book" and state.get("reply") else ""
        update = {"reply": f"{lead}\n\n{text}" if lead else text, "pending": question,
                  "accept_total": None, "next_step": "respond",
                  "events": [f"booking: {outcome.kind.value}"
                             + (f" at {outcome.failed_step}" if outcome.failed_step else "")]}
        if outcome.kind is BookingOutcomeKind.CONFIRMED:
            update |= {"status": "booked", "bookings": outcome.items}
        return update

    async def cancel(state: PlannerState) -> dict:
        """Show what a cancellation refunds under each policy and ask to confirm."""
        if state.get("status") != "booked":
            reply = ("Nothing has been booked yet, so there's nothing to cancel."
                     if state.get("status") != "cancelled" else "This trip is already cancelled.")
            return {"reply": reply, "pending": None, "next_step": "respond"}
        parts = state.get("cancel_parts") or []
        quote = await ctx.booking.refund_quote(state["trip_id"], set(parts) or None)
        if not quote.lines:
            return {"reply": "There's no active booking for that.", "next_step": "respond"}
        q = cancel_question(parts)
        return {"reply": render_refund(quote) + "\n\n" + render_question(q), "pending": q,
                "next_step": "respond", "events": [f"refund quote: ₹{quote.total_refund:,}"]}

    async def action(state: PlannerState, config: RunnableConfig) -> dict:
        name, _, arg = (state.get("action") or "").partition(":")
        trip_id, plan = state.get("trip_id"), state.get("presented")
        done = {"action": None, "next_step": "respond"}
        if name == "accept_price":
            return {**done, "accept_total": int(arg), "next_step": "book", "reply": None}
        if name == "retry":
            return {**done, "next_step": "book", "reply": None}
        if name == "keep":
            return {**done, "pending": None, "disruption": None,
                    "reply": "Okay, I've left everything as it is."}
        if name == "replan":
            comps = [c for c in arg.split(",") if c] or ["outbound", "return", "stay"]
            relax = Relaxations()
            exclude = [j.id for c, j in (("outbound", plan.outbound), ("return", plan.return_journey))
                       if c in comps and j is not None]
            relax.transport.exclude_ids = exclude
            if "stay" in comps and plan.stay:
                relax.stay.exclude_hotel_ids = [plan.stay.hotel.id]
            note = "I replaced the " + " and ".join(comps) + " you couldn't book as planned."
            return {**done, "relax": relax, "dirty": comps, "pins": pins_for(plan, set(comps), []),
                    "replans": 0, "adjustments": [note], "activity_cost": None, "pending": None,
                    "awaiting_approval": False, "next_step": "prepare",
                    "events": [f"action: re-plan {', '.join(comps)}"]}
        if name in GUIDED_ACTIONS:
            return {**done, **_guided_action(state, name, arg)}
        if name == "confirm_cancel":
            parts = set(state.get("cancel_parts") or []) or None
            return {**done, **await _cancel(state, parts, set())}
        a: Assessment | None = state.get("disruption")
        if name == "refund_only" and a:
            return {**done, **await _cancel(state, {a.disruption.component}, {a.disruption.component})}
        if name == "cancel_trip" and a:
            return {**done, **await _cancel(state, None, {a.disruption.component})}
        if name == "rebook" and a:
            opt = a.options[int(arg)]
            comp = a.disruption.component
            new = journey_bookable(comp, opt.journey) if opt.journey else stay_bookable(opt.stay)
            outcome = await ctx.booking.rebook(trip_id, plan.version + 1, new, plan.request)
            if outcome.kind is not BookingOutcomeKind.CONFIRMED:
                q = disruption_question(a)
                why = outcome.message or "the supplier couldn't confirm it"
                undo = f" ({'; '.join(outcome.compensations)})" if outcome.compensations else ""
                return {**done, "pending": q, "events": [f"rebook failed: {why}"],
                        "reply": f"❌ I couldn't book that one: {why}{undo}. Pick another option:\n\n"
                                 + render_question(q)}
            key = {"outbound": "outbound", "return": "return_journey", "stay": "stay"}[comp]
            new_plan = rebuilt(plan, state, **{key: opt.journey or opt.stay})
            lead = ("✅ Rebooked.\n\n" + "\n".join(render_items(outcome.items))
                    + f"\n\nI've {outcome.message}.\n\n")
            shown = await _show(state, plan, new_plan, lead)
            return {**done, **await _adopt(config, state, new_plan), **shown, "pending": None,
                    "disruption": None, "bookings": await ctx.booking.repo.active(trip_id),
                    "events": [f"rebooked {comp}: {outcome.items[0].pnr}"]}
        return {**done, "reply": "That option has expired. What would you like to do?"}

    async def _cancel(state: PlannerState, parts: set[str] | None, involuntary: set[str]) -> dict:
        trip_id = state["trip_id"]
        quote, failed = await ctx.booking.cancel(trip_id, parts, involuntary)
        active = await ctx.booking.repo.active(trip_id)
        reply = render_refund(quote, done=True) if quote.lines else ""
        if failed:
            reply += (f"\n\n⚠️ The supplier couldn't cancel the {' and '.join(failed)} right now. "
                      "It's still booked; say **cancel** again to retry.")
        if active and not failed:
            reply += "\n\nStill booked:\n\n" + "\n".join(render_items(active))
        return {"reply": reply.strip(), "pending": None, "disruption": None, "bookings": active,
                "status": "booked" if active else "cancelled",
                "events": [f"cancelled: refund ₹{quote.total_refund:,}"]}

    async def _adopt(config: RunnableConfig, state: PlannerState, new_plan: TripPlan) -> dict:
        await ctx.trips.save_plan(config["configurable"]["thread_id"], state.get("user_id"), new_plan)
        return {"presented": new_plan, "plan": new_plan}

    async def _show(state: PlannerState, old: TripPlan, new: TripPlan, lead: str) -> dict:
        changes = diff_plans(old, new)
        pres = await ctx.presenter.present_parts(new, use_llm=False, changes=changes,
                                                 previous_version=old.version)
        return {"reply": lead + pres.full, "brief": lead + pres.brief, "changes": changes}

    def rebuilt(plan: TripPlan, state: PlannerState, **parts) -> TripPlan:
        """The same trip with one component replaced: itinerary, costs and checks redone."""
        new = plan.model_copy(update={"version": plan.version + 1, **parts})
        r = new.request
        city = places.city(r.destination_city_id)
        weather_by_date = {dt.date.fromisoformat(k): v for k, v in (state.get("weather") or {}).items()}
        hotel = new.stay.hotel.location if new.stay else city.location
        attractions = ctx.attractions.available_during(city.id, r.start_date, r.end_date or r.start_date)
        built = ItineraryBuilder(r, city, attractions, weather_by_date, hotel).build(
            new.outbound, new.return_journey)
        costs = new.costs.model_copy(update={
            "outbound": new.outbound.total_cost if new.outbound else 0,
            "return_": new.return_journey.total_cost if new.return_journey else 0,
            "stay": new.stay.total_cost if new.stay else 0, "activities": built.activity_cost})
        new = new.model_copy(update={"days": built.days, "costs": costs})
        by_id = {a.id: a for a in ctx.attractions.for_city(city.id)}
        return new.model_copy(update={"issues": validate(new, city, by_id)})

    # ------------------------------------------------------------ guided booking

    def _guided_action(state: PlannerState, name: str, arg: str) -> dict:
        g = (state.get("guided") or Guided()).model_copy(deep=True)
        direction, _, value = arg.partition(":")
        if name == "plan":
            g.mode = "guided" if arg == "guided" else "auto"
            if g.mode == "auto":
                return {"guided": g, "pending": None, "relax": Relaxations(), "dirty": list(SEARCHES),
                        "pins": {}, "replans": 0, "adjustments": [], "activity_cost": None,
                        "awaiting_approval": False, "next_step": "prepare",
                        "events": ["plan mode: plan everything"]}
            return {"guided": g, "pending": None, "relax": Relaxations(), "next_step": "choose",
                    "dirty": sorted(set(SEARCHES) - TRANSPORT), "events": ["plan mode: step by step"]}
        g.direction = direction  # type: ignore[assignment]
        if name == "redate":  # another day for this direction (from an unavailable mode's card)
            mode, _, day_text = value.partition(":")
            day = dt.date.fromisoformat(day_text)
            r = state["request"]
            r = r.model_copy(update={"start_date": day} if direction == "outbound"
                             else {"end_date": day})
            g.reset(direction)
            g.classes.pop(direction, None)
            if mode != "any":
                g.modes[direction] = TransportMode(mode)
            leg = "there" if direction == "outbound" else "back"
            return {"guided": g, "request": r, "pending": None, "next_step": "choose",
                    "dirty": sorted(set(SEARCHES) - TRANSPORT),
                    "events": [f"guided: travel {leg} on {day.isoformat()}"]}
        if name == "mode":
            g.modes[direction] = TransportMode(value)
            g.classes.pop(direction, None)
            g.page, g.sort = 0, "best"
        elif name == "class":
            g.classes[direction] = value
            g.page, g.sort = 0, "best"
        elif name == "pick":
            g.picks[direction] = value
            if direction == "outbound":
                g.picks.pop("return", None)
                g.direction = "return"
            g.page, g.sort = 0, "best"
        elif name == "more":
            g.page += 1
        elif name == "sort":
            g.sort, g.page = value, 0  # type: ignore[assignment]
        elif name == "rechoose":
            g.classes.pop(direction, None)
            if value == "mode":
                g.modes.pop(direction, None)
            if direction == "return":
                g.rechoose = True
            g.page = 0
        return {"guided": g, "pending": None, "next_step": "choose",
                "events": [f"guided: {name} {arg}"]}

    async def _alternatives(r: TripRequest, direction: str, mode: TransportMode | None
                            ) -> list[tuple[dt.date, int]]:
        """The nearest other days (up to two, within 3 days) with something for this mode."""
        base = r.start_date if direction == "outbound" else r.end_date
        relax = GUIDED_SEARCH.model_copy(update={"only_mode": mode})
        found: list[tuple[dt.date, int]] = []
        for k in ALT_DAYS:
            day = base + dt.timedelta(days=k)
            if day <= ctx.clock.today():
                continue
            if direction == "outbound" and r.end_date and not r.one_way and day >= r.end_date:
                continue
            if direction == "return" and day <= r.start_date:
                continue
            res = await ctx.transport.find(r, direction, day, relax)
            if res.journeys:
                found.append((day, min(j.total_cost for j in res.journeys)))
                if len(found) == 2:
                    break
        return sorted(found)

    async def choose(state: PlannerState) -> dict:
        """The next guided step: search if needed, decide what has one answer, ask the rest."""
        r = state["request"]
        g = (state.get("guided") or Guided(mode="guided")).model_copy(deep=True)
        directions = ["outbound"] if r.one_way or r.end_date is None else ["outbound", "return"]
        update: dict = {"events": []}
        outcomes = {"outbound": state.get("outbound"), "return": state.get("return_")}
        for d in directions:
            key = search_key(r, d)
            if g.searched.get(d) != key or outcomes[d] is None:
                date = r.start_date if d == "outbound" else r.end_date
                res = await ctx.transport.find(r, d, date, GUIDED_SEARCH)
                outcomes[d] = res
                update["outbound" if d == "outbound" else "return_"] = res
                if d in g.searched:  # the search changed (dates, travellers): choose again
                    g.reset(d)
                g.searched[d] = key
                update["events"].append(f"{d}: {len(res.journeys)} options")
        notes: list[str] = []
        for d in directions:
            if d in g.picks:
                continue
            g.direction = d  # type: ignore[assignment]
            journeys = list(outcomes[d].journeys)
            if d == "return" and (out := _picked(outcomes["outbound"], g.picks.get("outbound"))):
                journeys = [j for j in journeys if j.departure > out.arrival]
            leg = "there" if d == "outbound" else "back"
            route = _route(r, d, places)
            date = r.start_date if d == "outbound" else r.end_date
            if not journeys:
                alts = await _alternatives(r, d, None)
                q = PendingQuestion(kind=PendingKind.CHOICE, options=[
                    redate_option(d, None, day, price) for day, price in alts],
                    text=f"Nothing {leg} ({route}) on {date:%a %d %b}. Pick another day?")
                if not alts:
                    text = (f"I couldn't find any bookable journey {leg} ({route}) within three "
                            f"days of {date:%d %b}. Try other dates, or a nearby destination.")
                    return {**update, "guided": g, "pending": None, "reply": text,
                            "next_step": "respond"}
                return {**update, "guided": g, "pending": q, "next_step": "respond",
                        "reply": render_question(q)}
            modes = modes_available(journeys)
            mode = g.modes.get(d)
            if mode is not None and mode not in modes:
                notes.append(f"There are no {PLURAL[mode]} {leg} on {date:%d %b}.")
                g.modes.pop(d, None)
                g.classes.pop(d, None)
                mode = None
            if mode is None and d == "return" and not g.rechoose:
                first = g.modes.get("outbound")
                if first in modes:
                    mode = g.modes[d] = first
            if mode is None:
                wanted = [m for m in r.preferences.preferred_modes if m in modes]
                if len(wanted) == 1:
                    mode = g.modes[d] = wanted[0]
                    notes.append(f"Going by {GUIDED_MODES[mode][0].lower()}, as you asked.")
                else:
                    missing = [m for m in GUIDED_MODES if m not in modes
                               and m not in r.preferences.avoid_modes]
                    unavailable: Alternatives = {m: await _alternatives(r, d, m) for m in missing}
                    q = mode_question(journeys, d, route, date, unavailable)
                    return {**update, "guided": g, "pending": q, "next_step": "respond",
                            "reply": _with_notes(notes, render_question(q))}
            classes = classes_available(journeys, mode)
            cls = g.classes.get(d)
            if cls is None and d == "return" and not g.rechoose and g.classes.get("outbound") in classes:
                cls = g.classes[d] = g.classes["outbound"]
            if cls is None:
                if g.wanted_class in classes:
                    cls = g.classes[d] = g.wanted_class
                    notes.append(f"Showing {GUIDED_CLASSES[cls][0]}, as you asked.")
                elif len(classes) == 1:
                    cls = g.classes[d] = classes[0]
                else:
                    q = class_question(journeys, d, mode)
                    return {**update, "guided": g, "pending": q, "next_step": "respond",
                            "reply": _with_notes(notes, render_question(q))}
            pool = [j for j in journeys if j.main_mode is mode and j.booking_ref
                    and j.booking_ref.option == cls]
            q = journey_question(pool, g, d, r.budget_total,
                                 can_change_mode=len(modes_available(journeys)) > 1,
                                 can_change_class=len(classes) > 1,
                                 same_as_outbound=d == "return" and not g.rechoose)
            return {**update, "guided": g, "pending": q, "next_step": "respond",
                    "reply": _with_notes(notes, render_question(q))}
        # Every journey is chosen: plan the rest around them.
        return {**update, "guided": g, "pending": None, "next_step": "prepare",
                "pins": {d: g.picks[d] for d in directions}, "replans": 0, "adjustments": [],
                "activity_cost": None, "awaiting_approval": False,
                "events": [*update["events"], "journeys chosen: " + ", ".join(directions)]}

    # -------------------------------------------------------------- disruption

    async def disrupt(state: PlannerState, config: RunnableConfig) -> dict:
        """A supplier event on a booked trip: assess it, fix what can be fixed, offer choices."""
        d: Disruption = state["event"]
        base = {"event": None, "next_step": "respond"}
        if state.get("status") != "booked":
            return {**base, "reply": "There's no booked trip on this conversation."}
        trip_id, plan = state["trip_id"], state["presented"]
        active = await ctx.booking.repo.active(trip_id)
        item = next((b for b in active if b.component == d.component), None)
        if item is None:
            return {**base, "reply": f"There's no active {d.component} booking."}
        await ctx.booking.repo.log(trip_id, "disruption", kind=d.kind.value, component=d.component,
                                   delay_minutes=d.delay_minutes)
        a = await ctx.disruptions.assess(plan, d, active)
        events = [f"disruption: {d.kind.value} {d.component}"]
        if d.kind is DisruptionKind.DELAYED:
            key = "outbound" if d.component == "outbound" else "return_journey"
            new_plan = rebuilt(plan, state, **{key: a.shifted})
            lead = (render_assessment(a, 0) + "\n\nNo action is needed from you; I've adjusted "
                    "the itinerary around the new times.\n\n")
            shown = await _show(state, plan, new_plan, lead)
            return {**base, **await _adopt(config, state, new_plan), **shown, "pending": None,
                    "events": [*events, "itinerary shifted"]}
        q = disruption_question(a)
        return {**base, "disruption": a, "pending": q,
                "reply": render_assessment(a, item.amount) + "\n\n" + render_question(q),
                "events": [*events, f"{len(a.options)} alternatives"]}

    async def await_approval(state: PlannerState) -> Command:
        """Pause until the traveller answers. The answer re-enters through intake."""
        plan = state["presented"]
        answer = interrupt({"type": "approval", "trip_id": state.get("trip_id"),
                            "version": plan.version, "total": plan.costs.total})
        return Command(goto="intake", update={"user_input": answer, "reply": None, "brief": None,
                                              "changes": [], "events": None})

    # ---------------------------------------------------------------- searches

    def prepare(state: PlannerState) -> dict:
        r = state["request"]
        focus = ctx.attractions.focus_point(r.destination_city_id)
        pins = state.get("pins") or {}
        return {"focus": focus, "events": [f"searching: {', '.join(state.get('dirty', [])) or 'none'}"
                                           + (f" (keeping {', '.join(pins)})" if pins else "")]}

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

    async def guide(state: PlannerState) -> dict:
        if "guide" not in state.get("dirty", []) or not ctx.tips:
            return {}
        r = state["request"]
        try:
            tips = await ctx.advisor.tips(r, places.city(r.destination_city_id).name)
        except Exception as e:  # advice is optional: never fail a plan over it
            log.warning("tips failed: %s", e)
            tips = []
        return {"tips": tips, "events": [f"guide: {len(tips)} tips"]}

    # --------------------------------------------------------------- decisions

    def optimize_node(state: PlannerState) -> dict:
        r = state["request"]
        city = places.city(r.destination_city_id)
        nights = max(r.nights or 0, 1)
        sights = [a for a in ctx.attractions.available_during(city.id, r.start_date,
                                                              r.end_date or r.start_date)
                  if a.must_see]
        estimate = sum(attraction_fee(a.fee, r.travellers) for a in sights[: nights * 2])
        relax = state["relax"]
        if state.get("activity_cost") is not None:
            estimate = (min(estimate, state["activity_cost"]) if relax.fewer_paid
                        else state["activity_cost"])
        pins = state.get("pins") or {}
        outs = _pinned((state.get("outbound") or TransportOutcome()).journeys, pins.get("outbound"), "id")
        rets = _pinned((state.get("return_") or TransportOutcome()).journeys, pins.get("return"), "id")
        stays = _pinned((state.get("stays") or StayOutcome()).candidates, pins.get("stay"), "offer_id")
        sel = optimize(request=r, city=city, outbound=outs, returns=rets, stays=stays,
                       activity_estimate=estimate, prefer_cheapest=relax.cheapest)
        msg = (f"optimize: infeasible ({sel.infeasible.value})" if sel.infeasible else
               f"optimize: ₹{sel.best.costs.total:,}" + ("" if sel.within_budget else " (over budget)"))
        return {"selection": sel, "dirty": [], "events": [msg]}

    def itinerary(state: PlannerState) -> dict:
        r = state["request"]
        city = places.city(r.destination_city_id)
        sel = state["selection"]
        presented = state.get("presented")
        version = (presented.version if presented else 0) + 1
        assumptions = _assumptions(state)
        if state.get("profile_note") and presented is None:
            assumptions.insert(0, state["profile_note"])
        base = dict(version=version, request=r, recovery_actions=state.get("adjustments", []),
                    assumptions=assumptions, notes=_search_notes(state), tips=state.get("tips") or [])
        if sel.best is None:
            # Nothing feasible: show what there is, so the checks name the real problem.
            # Journeys the traveller picked stay in (a missing hotel is not "no way back").
            pins = state.get("pins") or {}
            outs = (state.get("outbound") or TransportOutcome()).journeys
            picked_out = _picked(state.get("outbound"), pins.get("outbound"))
            best_out = picked_out or _cheapest(outs)
            plan = TripPlan(**base, outbound=best_out if picked_out or sel.infeasible
                            is not Infeasible.NO_OUTBOUND else None,
                            return_journey=_picked(state.get("return_"), pins.get("return")),
                            stay=_first((state.get("stays") or StayOutcome()).candidates))
            return {"plan": plan, "unscheduled": [], "events": ["itinerary: skipped (nothing to schedule)"]}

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
        return {"plan": plan, "unscheduled": built.unscheduled_must_see,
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
        g = state.get("guided")
        guided = g is not None and g.active
        budget = plan.request.budget_total
        fixed = plan.costs.outbound + plan.costs.return_
        if guided and budget and fixed >= budget and any(
                e.code is IssueCode.OVER_BUDGET for e in plan.errors):
            # The journeys the traveller picked already cost more than the whole budget: no
            # hotel or activity change can fix that, so ask now instead of trying.
            q = await ctx.replanner.build_question(plan, state.get("selection"))
            if q is not None:
                lead = (f"Your chosen journeys alone cost ₹{fixed:,}, more than your "
                        f"₹{budget:,} budget.")
                return {"pending": q, "reply": f"{lead} {render_question(q)}",
                        "next_step": "respond", "events": ["replan: journeys exceed the budget"]}
        out = await ctx.replanner.decide(plan, state["relax"], attempts, ctx.settings.max_replans,
                                         state.get("selection"),
                                         locked=frozenset(TRANSPORT) if guided else frozenset())
        if out.action is RecoveryAction.ASK_USER:
            if out.question is None:
                return {"next_step": "present",
                        "events": ["replan: no fix left; presenting best effort"]}
            return {"pending": out.question, "reply": render_question(out.question),
                    "next_step": "respond", "events": ["replan: asking the traveller"]}
        note = out.reason if out.reason != ACTION_LABEL[out.action] else f"I {ACTION_LABEL[out.action]}."
        if guided:  # the traveller's journeys stay pinned while the rest is fixed
            return {"relax": out.relax, "dirty": sorted(out.dirty), "replans": attempts + 1,
                    "pins": dict(g.picks), "adjustments": [*state.get("adjustments", []), note],
                    "next_step": "prepare", "events": [f"replan #{attempts + 1}: {out.action.value}"]}
        return {"relax": out.relax, "dirty": sorted(out.dirty), "replans": attempts + 1, "pins": {},
                "adjustments": [*state.get("adjustments", []), note], "next_step": "prepare",
                "events": [f"replan #{attempts + 1}: {out.action.value}"]}

    def route(state: PlannerState) -> str:
        return state["next_step"]

    async def present(state: PlannerState, config: RunnableConfig) -> dict:
        plan = state["plan"]
        previous = state.get("presented")
        changes = diff_plans(previous, plan) if previous and previous.is_valid else []
        trip_id = await ctx.trips.save_plan(config["configurable"]["thread_id"], state.get("user_id"), plan)
        pres = await ctx.presenter.present_parts(
            plan, use_llm=ctx.narrate, changes=changes,
            previous_version=previous.version if previous else None)
        reply, brief = pres.full, pres.brief
        if plan.is_valid:
            reply += f"\n\n{APPROVAL_PROMPT}"
            brief += f"\n\n{APPROVAL_PROMPT}"
        return {"reply": reply, "brief": brief, "changes": changes, "pending": None,
                "presented": plan, "trip_id": trip_id,
                "status": "draft", "awaiting_approval": plan.is_valid,
                "history": [("assistant", _history_note(plan))],
                "events": [f"saved {trip_id} v{plan.version}"]}

    def after_present(state: PlannerState) -> str:
        return "await_approval" if state.get("awaiting_approval") else END

    g = StateGraph(PlannerState)
    for name, fn in [("load_profile", load_profile), ("intake", intake), ("advise", advise),
                     ("respond", respond), ("finalize", finalize), ("book", book),
                     ("cancel", cancel), ("action", action), ("disrupt", disrupt),
                     ("prepare", prepare),
                     ("outbound", outbound), ("return", return_), ("stay", stay),
                     ("weather", weather), ("guide", guide), ("optimize", optimize_node),
                     ("itinerary", itinerary), ("validate", validate_node), ("replan", replan),
                     ("present", present), ("choose", choose)]:
        g.add_node(name, fn)
    g.add_node("await_approval", await_approval, destinations=("intake",))

    g.add_conditional_edges(START, lambda s: "disrupt" if s.get("event") else "load_profile",
                            ["disrupt", "load_profile"])
    g.add_edge("load_profile", "intake")
    g.add_conditional_edges("intake", route, ["prepare", "respond", "advise", "finalize", "cancel",
                                              "action", "choose"])
    g.add_conditional_edges("choose", route, ["respond", "prepare"])
    g.add_edge("advise", "respond")
    g.add_conditional_edges("respond", after_respond, ["await_approval", END])
    g.add_conditional_edges("finalize", route, ["respond", "book"])
    g.add_edge("book", "respond")
    g.add_edge("cancel", "respond")
    g.add_edge("disrupt", "respond")
    g.add_conditional_edges("action", route, ["respond", "book", "prepare", "choose"])
    for branch in ("outbound", "return", "stay", "weather", "guide"):
        g.add_edge("prepare", branch)
    g.add_edge(["outbound", "return", "stay", "weather", "guide"], "optimize")
    g.add_edge("optimize", "itinerary")
    g.add_edge("itinerary", "validate")
    g.add_conditional_edges("validate", after_validate, ["present", "replan"])
    g.add_conditional_edges("replan", route, ["prepare", "respond", "present"])
    g.add_conditional_edges("present", after_present, ["await_approval", END])
    return g.compile(checkpointer=checkpointer)


# ------------------------------------------------------------------ helpers

def _pinned(items: list, pin: str | None, attr: str) -> list:
    if not pin:
        return items
    kept = [x for x in items if getattr(x, attr) == pin]
    return kept or items  # pinned option no longer offered: choose freely


GUIDED_ACTIONS = {"plan", "mode", "class", "pick", "more", "sort", "rechoose", "redate"}


def _picked(outcome: TransportOutcome | None, journey_id: str | None) -> Journey | None:
    if outcome is None or not journey_id:
        return None
    return next((j for j in outcome.journeys if j.id == journey_id), None)


def _route(r: TripRequest, direction: str, places) -> str:
    a, b = places.city(r.origin_city_id).name, places.city(r.destination_city_id).name
    return f"{a} → {b}" if direction == "outbound" else f"{b} → {a}"


def _trip_summary(r: TripRequest, places) -> str:
    bits = [_route(r, "outbound", places)]
    if r.start_date:
        bits.append(f"{r.start_date:%d %b}" + (f" – {r.end_date:%d %b}" if r.end_date else ""))
    t = r.travellers.total
    bits.append(f"{t} traveller{'s' if t != 1 else ''}")
    if r.budget_total:
        bits.append(f"budget ₹{r.budget_total:,}")
    return " · ".join(bits)


def _with_notes(notes: list[str], text: str) -> str:
    return " ".join(notes) + "\n\n" + text if notes else text


def _stage(state: dict) -> str:
    if state.get("status") in ("booked", "cancelled"):
        return "booked"
    g: Guided | None = state.get("guided")
    pending = state.get("pending")
    kinds = {(o.action or "").partition(":")[0] for o in pending.options} if pending else set()
    if "plan" in kinds:
        return "plan_mode"
    if g is not None and g.active and kinds & GUIDED_ACTIONS:
        return g.direction
    if state.get("presented") is not None or state.get("awaiting_approval"):
        return "review"
    return g.direction if g is not None and g.active else "details"


def _selected(state: dict) -> dict[str, Journey]:
    g: Guided | None = state.get("guided")
    if g is None or not g.active:
        return {}
    out = {}
    for d, key in (("outbound", "outbound"), ("return", "return_")):
        if j := _picked(state.get(key), g.picks.get(d)):
            out[d] = j
    return out


def _cheapest(journeys):
    return min(journeys, key=lambda j: j.total_cost) if journeys else None


def _first(items):
    return items[0] if items else None


def _assumptions(state: PlannerState) -> list[str]:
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
               OptimizationResult, DailyWeather, Coordinates, GuideTip, BookingItem, Disruption,
               Assessment, Guided]

BOOKED_NOTE = ("Your trip is booked. To change something, cancel that part (e.g. “cancel the "
               "hotel”) and I'll help you find a replacement, or say **cancel** to see refunds.")


def _reachable_types(roots: list[type]) -> set[tuple[str, str]]:  # kept for tests/back-compat
    return reachable_types(roots)


class TripPlanner:
    """Facade used by the CLI (and later the API): one call per user message."""

    def __init__(self, ctx: PlannerContext, checkpointer: Any) -> None:
        self.ctx = ctx
        self.graph = build_graph(ctx, checkpointer)
        self._callbacks = langchain_callbacks(ctx.settings)

    async def chat(self, text: str, thread_id: str | None = None,
                   user_id: str | None = None, choice: int | None = None) -> TurnResult:
        result = None
        async for item in self.chat_stream(text, thread_id, user_id, choice=choice):
            if isinstance(item, TurnResult):
                result = item
        return result

    async def chat_stream(self, text: str, thread_id: str | None = None, user_id: str | None = None,
                          *, choice: int | None = None) -> AsyncIterator["Progress | TurnResult"]:
        """Yields a Progress per graph step as it finishes, then the TurnResult. `choice` is the
        1-based option the traveller clicked; `text` is then just what the chat shows."""
        thread_id = thread_id or uuid.uuid4().hex
        config = self._config(thread_id, user_id)
        # Guardrails run before the graph: LangGraph checkpoints a turn's input before the first
        # node, so redacting inside the graph would be too late to keep PII out of storage.
        screened = screen_input(text)
        notices = [screened.notice] if screened.notice else []
        if screened.injection:  # refused without a model call; the conversation is untouched
            log.info("guardrail: prompt injection refused (thread %s)", thread_id)
            snapshot = await self.graph.aget_state(config)
            result = (await self._result(thread_id, config) if snapshot.values
                      else TurnResult(thread_id=thread_id, reply=""))
            yield result.model_copy(update={
                "reply": INJECTION_REPLY, "brief": INJECTION_REPLY, "changes": [],
                "notices": notices, "events": ["guardrail: prompt injection refused"],
                "usage": {"calls": 0, "live_calls": 0, "tokens": 0, "llm_ms": 0, "failed": 0}})
            return
        text = screened.text
        snapshot = await self.graph.aget_state(config)
        if snapshot.interrupts:  # paused at the approval step: this message is the answer
            await self.graph.aupdate_state(config, {"choice": choice})
            payload: Any = Command(resume=text)
        else:
            payload = {"user_input": text, "events": None, "reply": None, "brief": None,
                       "changes": [], "event": None, "choice": choice}
        with track() as usage:
            async for p in self._stream(payload, config):
                yield p
            result = await self._result(thread_id, config)
        result.usage = usage.summary()
        result.notices = notices
        yield result

    async def notify(self, thread_id: str, event: Disruption) -> TurnResult:
        """A supplier pushed a change (delay, cancellation, overbooking) for this thread's trip."""
        config = self._config(thread_id, None)
        snapshot = await self.graph.aget_state(config)
        if snapshot.interrupts:  # a plan is waiting for approval: nothing is booked yet
            return TurnResult(thread_id=thread_id, reply="There's no booked trip on this conversation.")
        with track() as usage:
            async for _ in self._stream({"event": event, "events": None, "reply": None,
                                         "brief": None, "changes": []}, config):
                pass
            result = await self._result(thread_id, config)
        result.usage = usage.summary()
        return result

    async def state(self, thread_id: str) -> TurnResult | None:
        """Where a conversation stands (e.g. a page reload). None if the thread is unknown."""
        config = self._config(thread_id, None)
        snapshot = await self.graph.aget_state(config)
        if not snapshot.values:
            return None
        return await self._result(thread_id, config)

    def _config(self, thread_id: str, user_id: str | None) -> RunnableConfig:
        config: RunnableConfig = {"configurable": {"thread_id": thread_id, "user_id": user_id},
                                  "recursion_limit": 80}
        if self._callbacks:  # tracing (optional): one trace per graph run, grouped by thread
            config |= {"callbacks": self._callbacks, "metadata": trace_metadata(thread_id, user_id),
                       "run_name": "trip-planner turn"}
        return config

    async def _stream(self, payload: Any, config: RunnableConfig) -> AsyncIterator["Progress"]:
        # "tasks" mode reports each node when it starts and when it finishes (with its update).
        async for task in self.graph.astream(payload, config, stream_mode="tasks"):
            node = task["name"]
            if node.startswith("__"):
                continue
            label = NODE_LABELS.get(node, node)
            if "result" not in task:
                yield Progress(node=node, label=label, state="started")
                continue
            if task.get("error"):  # the run raises it; nothing to report as done
                continue
            result = task["result"]
            events = result.get("events") or [] if isinstance(result, dict) else []
            yield Progress(node=node, label=label, events=events)

    async def _result(self, thread_id: str, config: RunnableConfig) -> TurnResult:
        state = (await self.graph.aget_state(config)).values
        brief = state.get("brief")
        return TurnResult(thread_id=thread_id, reply=scrub_output(state.get("reply") or ""),
                          brief=scrub_output(brief) if brief else None, changes=state.get("changes") or [],
                          plan=state.get("presented") or state.get("plan"),
                          pending=state.get("pending"), trip_id=state.get("trip_id"),
                          status=state.get("status", "draft"),
                          awaiting_approval=bool(state.get("awaiting_approval")),
                          bookings=state.get("bookings") or [], events=state.get("events") or [],
                          stage=_stage(state), selected=_selected(state),
                          request=state.get("request"), route=self._route(state.get("request")))

    def _route(self, r: TripRequest | None) -> str | None:
        if r is None or not r.origin_city_id or not r.destination_city_id:
            return None
        return _route(r, "outbound", self.ctx.providers.places)
