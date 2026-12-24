"""Workflow nodes. Each is a small function of the shared state.

Waiting for the traveller: a node calls `interrupt(payload)` exactly once; the API resumes it with
`{"choice": {...}}` (a card click, no LLM call), `{"text": "..."}` (free text, understood by
one LLM call) or `{"form": {...}}` (the search form). Code before the interrupt is deterministic
because LangGraph re-runs the node from the top on resume.

Routing: after any change, nodes go back to `check_details`, which sends the flow to the first
step that is still incomplete. Changing a detail clears only what depended on it.
"""

import datetime as dt
import logging
from typing import Literal

from langgraph.config import get_config
from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from app.graph.state import Deps, TripState
from app.schemas import MODES, Budget, HotelOption, Itinerary, TransportOption, TripDetails, UserTurn, Weather
from app.services import bookings, hotels, itinerary, llm, transport
from app.services import budget as budgets
from app.services.cities import City, get_cities
from app.services.validation import (
    DETAIL_QUESTIONS,
    detail_problems,
    missing_details,
)
from app.services.validation import validate_plan as check_plan
from app.services.weather import get_weather

log = logging.getLogger(__name__)

PLAN_KEYS = {  # what each kind of change invalidates
    "trip": ["mode_cards", "outbound_options", "return_options", "outbound", "inbound", "hotel_options",
             "hotel", "budget", "budget_accepted", "weather", "knowledge", "itinerary", "issues", "corrections"],
    "mode": ["outbound_options", "return_options", "outbound", "inbound", "budget", "budget_accepted",
             "itinerary", "issues", "corrections"],
    "transport": ["outbound", "inbound", "budget", "budget_accepted", "itinerary", "issues", "corrections"],
    "hotel": ["hotel", "budget", "budget_accepted", "itinerary", "issues", "corrections"],
    "budget": ["budget", "budget_accepted", "issues", "corrections"],
    "itinerary": ["itinerary", "knowledge", "issues", "corrections"],
}
EMPTY = {"budget_accepted": False, "corrections": 0, "knowledge": [], "issues": [], "mode_cards": [],
         "outbound_options": [], "return_options": [], "hotel_options": []}


def clear(*groups: str) -> dict:
    keys = {k for g in groups for k in PLAN_KEYS[g]}
    return {k: EMPTY.get(k) for k in keys}


def say(text: str) -> dict:
    return {"role": "assistant", "content": text}


def user(text: str) -> dict:
    return {"role": "user", "content": text}


def details_of(state: TripState) -> TripDetails:
    return TripDetails(**(state.get("details") or {}))


def cities_of(d: TripDetails) -> tuple[City, City]:
    c = get_cities()
    return c.get(d.origin), c.get(d.destination)


def money(n: int) -> str:
    return f"₹{n:,}"


def transport_label(t: dict) -> str:
    o = TransportOption(**t)
    return (f"{o.operator} {o.number} · {o.depart:%d %b %H:%M} → {o.arrive:%H:%M} · "
            f"{o.travel_class} · {money(o.price)}")


def hotel_label(h: dict) -> str:
    return f"{h['name']} ({h['area']}) · {money(h['price_per_night'])}/night"


def known_text(d: TripDetails) -> str:
    o, dst = cities_of(d)
    parts = [f"from {o.name}" if o else None, f"to {dst.name}" if dst else None,
             f"{d.start_date} to {d.end_date}" if d.start_date and d.end_date else None,
             f"{d.travellers} traveller(s)" if d.travellers else None,
             f"budget {money(d.budget)}" if d.budget else None, f"by {d.mode}" if d.mode else None,
             f"interests: {', '.join(d.interests)}" if d.interests else None]
    return ", ".join(p for p in parts if p) or "nothing yet"


# ---------------------------------------------------------------------------------------------
# Understanding input
# ---------------------------------------------------------------------------------------------

DETAIL_FIELDS = ("origin", "destination", "start_date", "end_date", "nights", "travellers", "budget", "mode",
                 "interests", "preferences")


def has_details(turn: UserTurn) -> bool:
    return turn.no_budget or any(getattr(turn, f) not in (None, []) for f in DETAIL_FIELDS)


def apply_turn(d: TripDetails, turn: UserTurn) -> tuple[TripDetails, set[str], list[str]]:
    """Merge what the message said into the details. Returns (details, changed fields, notes)."""
    new = d.model_copy(deep=True)
    notes = []
    for field in ("origin", "destination"):
        text = getattr(turn, field)
        if text:
            city = get_cities().find(text)
            if city:
                setattr(new, field, city.id)
            else:
                notes.append(f"Sorry, I don't have travel data for **{text}** yet. I cover 56 popular Indian "
                             "destinations, such as Goa, Jaipur, Manali, Ooty, Shillong and Varanasi.")
    if turn.start_date:
        new.start_date = turn.start_date
    if turn.end_date:
        new.end_date = turn.end_date
    elif turn.nights and new.start_date:
        new.end_date = new.start_date + dt.timedelta(days=turn.nights)
    elif turn.start_date and d.start_date and d.end_date:  # dates moved: keep the trip length
        new.end_date = turn.start_date + dt.timedelta(days=d.nights)
    if turn.travellers:
        new.travellers = turn.travellers
    if turn.budget:
        new.budget = turn.budget
    elif turn.no_budget:
        new.budget = None
    if turn.mode:
        new.mode = turn.mode
    if turn.interests:
        new.interests = turn.interests
    if turn.preferences:
        new.preferences = turn.preferences
    changed = {f for f in TripDetails.model_fields if getattr(new, f) != getattr(d, f)}
    return new, changed, notes


def resets_for(changed: set[str], state: TripState) -> dict:
    if changed & {"origin", "destination", "start_date", "end_date", "travellers"}:
        return clear("trip")
    update: dict = {}
    if "mode" in changed:
        update |= clear("mode")
    if "budget" in changed:
        update |= clear("budget")
    if changed & {"interests", "preferences"}:
        update |= clear("itinerary")
    if changed & {"budget", "preferences"} and not state.get("hotel"):
        update["hotel_options"] = []  # re-rank hotels for the new budget / wishes
    return update


async def answer_question(state: TripState, runtime: Runtime[Deps], question: str,
                          destination: str | None = None) -> str:
    city = get_cities().get(destination or details_of(state).destination)
    if not city:
        return "Tell me where you're heading and I'll answer from my travel guides for that place."
    kb = runtime.context.kb
    passages = await _search(kb, city.id, question, 4) if kb else []
    try:
        return await llm.answer(runtime.context.model, question, city.name, passages)
    except llm.LLMUnavailable as e:
        return f"{e} Here is what my guides say:\n\n" + "\n\n".join(p.text for p in passages[:2])


async def _search(kb, city_id: str, query: str, k: int) -> list:
    import asyncio

    return await asyncio.to_thread(kb.search, city_id, query, k)


async def read_text(state: TripState, runtime: Runtime[Deps], text: str, screen: str,
                    here: str) -> tuple[UserTurn | None, Command | None]:
    """Understand free text at a choice point. Handles questions and detail changes itself
    (returning a Command); returns the turn for the node to handle picks and yes/no."""
    d = details_of(state)
    try:
        turn = await llm.understand(runtime.context.model, text, runtime.context.today(), known_text(d), screen)
    except llm.LLMUnavailable as e:
        return None, Command(update={"messages": [say(f"{e} Please use the buttons for now.")]}, goto=here)
    if turn.intent == "question":
        reply = await answer_question(state, runtime, turn.question or text)
        return None, Command(update={"messages": [say(reply)]}, goto=here)
    if turn.intent == "trip_details" or (has_details(turn) and turn.intent not in ("select_option", "confirm")):
        new, changed, notes = apply_turn(d, turn)
        if not changed:
            return None, Command(update={"messages": [say(" ".join(notes) or "That's what I have already.")]},
                                 goto=here)
        update = {"details": new.model_dump(mode="json"), **resets_for(changed, state)}
        update["messages"] = [say(" ".join(notes) or f"Updated: {known_text(new)}.")]
        return None, Command(update=update, goto="check_details")
    return turn, None


# ---------------------------------------------------------------------------------------------
# 1. Trip details
# ---------------------------------------------------------------------------------------------

def form_to_details(form: dict, d: TripDetails) -> tuple[TripDetails, list[str]]:
    c = get_cities()
    notes = []
    values = d.model_dump()
    for field in ("origin", "destination"):
        if form.get(field):
            city = c.get(form[field]) or c.find(form[field])
            if city:
                values[field] = city.id
            else:
                notes.append(f"Sorry, I don't have travel data for **{form[field]}** yet.")
    for field in ("start_date", "end_date", "travellers", "budget", "mode", "interests", "preferences"):
        if form.get(field) not in (None, "", []):
            values[field] = form[field]
    return TripDetails(**values), notes


async def collect_details(state: TripState, runtime: Runtime[Deps]) -> Command[Literal["check_details"]]:
    inbox = state.get("inbox") or {}
    update: dict = {"inbox": None, "stage": "details"}
    if state.get("stage") == "booked":  # a new message after booking starts a new trip
        update |= clear("trip") | {"details": {}, "asked": [], "booking": None}
        d = TripDetails()
    else:
        d = details_of(state)
    messages, notes = [], []
    changed: set[str] = set()

    if inbox.get("form"):
        new, notes = form_to_details(inbox["form"], d)
        messages.append(user(f"Plan a trip: {known_text(new)}."))
        changed = {f for f in TripDetails.model_fields if getattr(new, f) != getattr(d, f)}
        d = new
        if "budget" in inbox["form"]:
            update["asked"] = [*state.get("asked", []), "budget"]
    elif inbox.get("text"):
        text = inbox["text"]
        messages.append(user(text))
        try:
            turn = await llm.understand(runtime.context.model, text, runtime.context.today(), known_text(d),
                                        "Nothing yet: we are collecting trip details.")
        except llm.LLMUnavailable as e:
            turn = None
            notes.append(f"{e} You can fill in the trip form instead.")
        if turn:
            if turn.intent == "question" and not has_details(turn):
                notes.append(await answer_question(state, runtime, turn.question or text, d.destination))
            new, changed, more = apply_turn(d, turn)
            notes += more
            d = new
            if turn.no_budget:
                update["asked"] = [*state.get("asked", []), "budget"]

    profile = state.get("profile") or {}
    if not d.origin and profile.get("home_city") and d.destination != profile["home_city"]:
        d.origin = profile["home_city"]
        home = get_cities().get(d.origin)
        notes.append(f"I've assumed you're starting from {home.name}, your home city; just say if not.")
    if not d.interests and profile.get("interests"):
        d.interests = list(profile["interests"])

    update |= resets_for(changed, state) if state.get("stage") != "booked" else {}
    update["details"] = d.model_dump(mode="json")
    update["messages"] = messages + [say(n) for n in notes]
    return Command(update=update, goto="check_details")


def next_step(state: TripState) -> str:
    d = details_of(state)
    if not d.mode:
        return "choose_mode"
    if not state.get("outbound_options"):
        return "search_transport"
    if not state.get("outbound") or not state.get("inbound"):
        return "pick_transport"
    if not state.get("hotel_options"):
        return "search_hotels"
    if not state.get("hotel"):
        return "pick_hotel"
    return "calculate_budget"


def check_details(state: TripState, runtime: Runtime[Deps]) -> Command[Literal[
        "ask_details", "choose_mode", "search_transport", "pick_transport", "search_hotels", "pick_hotel",
        "calculate_budget"]]:
    """Plain-Python validation of the details; asks only for what is missing, once."""
    d = details_of(state)
    problems = detail_problems(d, runtime.context.today())
    if problems:  # clear the offending values so they get asked again
        if any("date" in p for p in problems):
            d.start_date = d.end_date = None
        if any("same" in p for p in problems):
            d.destination = None
        if any("travellers" in p for p in problems):
            d.travellers = None
        if any("budget" in p for p in problems):
            d.budget = None
    missing = missing_details(d)
    asked = list(state.get("asked", []))
    wants_budget = d.budget is None and "budget" not in asked
    if not missing and not wants_budget:
        return Command(update={"details": d.model_dump(mode="json")}, goto=next_step(state))

    parts = list(problems)
    if missing:
        needs = [DETAIL_QUESTIONS[m] for m in missing]
        text = needs[0] if len(needs) == 1 else ", ".join(needs[:-1]) + " and " + needs[-1]
        parts.append(f"To plan this, tell me {text}.")
        if wants_budget:
            parts.append("If you have a total budget in mind, mention that too.")
    else:
        parts.append("What's your total budget for the trip? (Say \"no budget\" if you're flexible.)")
    if wants_budget:
        asked.append("budget")  # asked once; never repeated
    return Command(update={"details": d.model_dump(mode="json"), "question": " ".join(parts), "asked": asked,
                           "stage": "details"}, goto="ask_details")


def ask_details(state: TripState) -> Command[Literal["collect_details"]]:
    reply = interrupt({"kind": "details", "message": state["question"]})
    return Command(update={"inbox": reply, "messages": [say(state["question"])]}, goto="collect_details")


# ---------------------------------------------------------------------------------------------
# 2. Transport
# ---------------------------------------------------------------------------------------------

async def choose_mode(state: TripState, runtime: Runtime[Deps]) -> Command[Literal[
        "choose_mode", "check_details"]]:
    d = details_of(state)
    o, dst = cities_of(d)
    cards = transport.mode_summary(o, dst, d.start_date)
    prompt = f"How would you like to travel from {o.name} to {dst.name}?"
    reply = interrupt({"kind": "mode", "message": prompt, "cards": cards,
                       "preferred": (state.get("profile") or {}).get("preferred_mode")})
    messages = [say(prompt)]
    mode = None
    if reply.get("choice"):
        mode = reply["choice"].get("mode")
    elif reply.get("text"):
        messages.append(user(reply["text"]))
        screen = "Travel modes: " + ", ".join(f"{i}) {c['mode']}" for i, c in enumerate(cards, 1))
        turn, cmd = await read_text(state, runtime, reply["text"], screen, "choose_mode")
        if cmd:
            cmd.update["messages"] = messages + cmd.update.get("messages", [])
            return cmd
        if turn.intent == "select_option" and turn.option_number and 1 <= turn.option_number <= len(cards):
            mode = cards[turn.option_number - 1]["mode"]
    card = next((c for c in cards if c["mode"] == mode), None)
    if not card:
        return Command(update={"messages": messages + [say("Please choose flight, train or bus.")]},
                       goto="choose_mode")
    if reply.get("choice"):
        messages.append(user(mode.title()))
    if not card["available"]:
        return Command(update={"messages": messages + [say(f"{mode.title()} isn't possible here: {card['reason']}.")]},
                       goto="choose_mode")
    d.mode = mode
    return Command(update={"details": d.model_dump(mode="json"), "messages": messages, **clear("mode")},
                   goto="check_details")


def search_transport(state: TripState) -> Command[Literal["pick_transport", "choose_mode"]]:
    d = details_of(state)
    o, dst = cities_of(d)
    out = transport.search(d.mode, o, dst, d.start_date, "outbound")
    back = transport.search(d.mode, dst, o, d.end_date, "return")
    if not out or not back:
        reason = transport.unavailable_reason(d.mode, o, dst) or "no seats on these dates"
        message = say(f"No {d.mode} journeys: {reason}. Please pick another mode.")
        d.mode = None
        return Command(update={"details": d.model_dump(mode="json"), "messages": [message]},
                       goto="choose_mode")
    return Command(update={"outbound_options": [t.model_dump(mode="json") for t in out],
                           "return_options": [t.model_dump(mode="json") for t in back],
                           "outbound": None, "inbound": None, "stage": "transport"}, goto="pick_transport")


async def pick_transport(state: TripState, runtime: Runtime[Deps]) -> Command[Literal[
        "pick_transport", "check_details"]]:
    d = details_of(state)
    o, dst = cities_of(d)
    direction = "outbound" if not state.get("outbound") else "return"
    options = state["outbound_options"] if direction == "outbound" else state["return_options"]
    src, to, date = (o, dst, d.start_date) if direction == "outbound" else (dst, o, d.end_date)
    prompt = f"Choose your {d.mode} from {src.name} to {to.name} on {date:%a %d %b}."
    reply = interrupt({"kind": "transport", "direction": direction, "message": prompt, "options": options})
    messages = [say(prompt)]
    picked = None
    if reply.get("choice"):
        if reply["choice"].get("action") == "change_mode":
            d.mode = None
            return Command(update={"details": d.model_dump(mode="json"), "messages": messages, **clear("mode")},
                           goto="check_details")
        picked = next((t for t in options if t["id"] == reply["choice"].get("option_id")), None)
    elif reply.get("text"):
        messages.append(user(reply["text"]))
        screen = "Options: " + "; ".join(f"{i}) {transport_label(t)}" for i, t in enumerate(options, 1))
        turn, cmd = await read_text(state, runtime, reply["text"], screen, "pick_transport")
        if cmd:
            cmd.update["messages"] = messages + cmd.update.get("messages", [])
            return cmd
        if turn.intent == "select_option" and turn.option_number and 1 <= turn.option_number <= len(options):
            picked = options[turn.option_number - 1]
    if not picked:
        return Command(update={"messages": messages + [say("Please pick one of the options (e.g. \"2\").")]},
                       goto="pick_transport")
    if reply.get("choice"):
        messages.append(user(transport_label(picked)))
    if direction == "outbound":
        return Command(update={"outbound": picked, "messages": messages, **clear("budget"), "itinerary": None},
                       goto="pick_transport")
    if TransportOption(**picked).depart <= TransportOption(**state["outbound"]).arrive:
        return Command(update={"messages": messages + [say("That leaves before you arrive; pick a later one.")]},
                       goto="pick_transport")
    return Command(update={"inbound": picked, "messages": messages, **clear("budget"), "itinerary": None},
                   goto="check_details")


# ---------------------------------------------------------------------------------------------
# 3. Hotel
# ---------------------------------------------------------------------------------------------

def search_hotels(state: TripState) -> Command[Literal["pick_hotel"]]:
    d = details_of(state)
    _, dst = cities_of(d)
    max_per_night = None
    if d.budget:  # share left for the hotel after transport and day-to-day costs (mid-range estimate)
        fares = (state["outbound"]["price"] + state["inbound"]["price"]) * d.travellers
        daily = budgets.FOOD_PER_PERSON_DAY["mid"] * dst.cost_index * d.travellers * (d.nights + 1)
        max_per_night = max(0, int((d.budget - fares - daily * 1.4) / max(d.nights, 1)))
    options = hotels.search(dst, d.start_date, d.travellers, d.preferences, max_per_night)
    return Command(update={"hotel_options": [h.model_dump(mode="json") for h in options], "stage": "hotel"},
                   goto="pick_hotel")


async def pick_hotel(state: TripState, runtime: Runtime[Deps]) -> Command[Literal["pick_hotel", "check_details"]]:
    d = details_of(state)
    _, dst = cities_of(d)
    options = state["hotel_options"]
    prompt = (f"Choose your stay in {dst.name}: {d.nights} night(s) from {d.start_date:%d %b} "
              f"for {d.travellers} guest(s).")
    reply = interrupt({"kind": "hotel", "message": prompt, "options": options, "nights": d.nights})
    messages = [say(prompt)]
    picked = None
    if reply.get("choice"):
        picked = next((h for h in options if h["id"] == reply["choice"].get("option_id")), None)
    elif reply.get("text"):
        messages.append(user(reply["text"]))
        screen = "Hotels: " + "; ".join(f"{i}) {hotel_label(h)}" for i, h in enumerate(options, 1))
        turn, cmd = await read_text(state, runtime, reply["text"], screen, "pick_hotel")
        if cmd:
            cmd.update["messages"] = messages + cmd.update.get("messages", [])
            return cmd
        if turn.intent == "select_option" and turn.option_number and 1 <= turn.option_number <= len(options):
            picked = options[turn.option_number - 1]
    if not picked:
        return Command(update={"messages": messages + [say("Please pick one of the hotels (e.g. \"1\").")]},
                       goto="pick_hotel")
    if reply.get("choice"):
        messages.append(user(hotel_label(picked)))
    return Command(update={"hotel": picked, "messages": messages, **clear("budget"), "itinerary": None},
                   goto="check_details")


# ---------------------------------------------------------------------------------------------
# 4. Budget
# ---------------------------------------------------------------------------------------------

def _cost(state: TripState) -> Budget:
    d = details_of(state)
    _, dst = cities_of(d)
    return budgets.calculate(dst, d.travellers, d.nights, TransportOption(**state["outbound"]),
                             TransportOption(**state["inbound"]), HotelOption(**state["hotel"]), d.budget)


def calculate_budget(state: TripState) -> Command[Literal["optimise_budget", "fetch_weather"]]:
    cost = _cost(state)
    update = {"budget": cost.model_dump(mode="json"), "stage": "budget"}
    if cost.over_by and not state.get("budget_accepted"):
        return Command(update=update, goto="optimise_budget")
    return Command(update=update, goto="fetch_weather")


def _alternatives(d: TripDetails, o: City, dst: City) -> tuple[list[TransportOption], list[TransportOption]]:
    out, back = [], []
    for mode in MODES:
        out += transport.search(mode, o, dst, d.start_date, "outbound")
        back += transport.search(mode, dst, o, d.end_date, "return")
    return out, back


async def optimise_budget(state: TripState, runtime: Runtime[Deps]) -> Command[Literal[
        "optimise_budget", "check_details", "fetch_weather"]]:
    d = details_of(state)
    o, dst = cities_of(d)
    current = (TransportOption(**state["outbound"]), TransportOption(**state["inbound"]),
               HotelOption(**state["hotel"]))
    cost = Budget(**state["budget"])
    out_all, back_all = _alternatives(d, o, dst)
    suggestion, lowest = budgets.optimise(dst, d.travellers, d.nights, d.budget, current, out_all, back_all,
                                          hotels.all_for(dst, d.start_date, d.travellers))
    if suggestion:
        message = (f"Your plan comes to {money(cost.total)}, {money(cost.over_by)} over your "
                   f"{money(d.budget)} budget. This combination fits ({money(suggestion.budget.total)}, saving "
                   f"{money(suggestion.saving)}):")
        offer = {"outbound": suggestion.outbound.model_dump(mode="json"),
                 "inbound": suggestion.inbound.model_dump(mode="json"),
                 "hotel": suggestion.hotel.model_dump(mode="json"),
                 "budget": suggestion.budget.model_dump(mode="json"), "changes": suggestion.changes,
                 "saving": suggestion.saving}
    else:
        offer = None
        message = (f"Your plan comes to {money(cost.total)}, {money(cost.over_by)} over your {money(d.budget)} "
                   f"budget, and even the cheapest options cost {money(lowest)}. You can raise the budget, "
                   "keep this plan anyway, or change the trip (fewer nights or other dates).")
    reply = interrupt({"kind": "budget", "message": message, "budget": cost.model_dump(mode="json"),
                       "suggestion": offer, "lowest": lowest})
    messages = [say(message)]
    action = (reply.get("choice") or {}).get("action")
    if reply.get("text"):
        messages.append(user(reply["text"]))
        turn, cmd = await read_text(state, runtime, reply["text"],
                                    "Budget choices: accept the cheaper combination, keep my plan, or raise "
                                    "the budget.", "optimise_budget")
        if cmd:
            cmd.update["messages"] = messages + cmd.update.get("messages", [])
            return cmd
        action = {"confirm": "accept" if offer else "keep", "decline": "keep"}.get(turn.intent)
    if action == "accept" and offer:
        if reply.get("choice"):
            messages.append(user("Use the cheaper combination"))
        d.mode = suggestion.outbound.mode
        out = transport.search(d.mode, o, dst, d.start_date, "outbound")
        back = transport.search(d.mode, dst, o, d.end_date, "return")
        update = {"details": d.model_dump(mode="json"), "outbound": offer["outbound"], "inbound": offer["inbound"],
                  "hotel": offer["hotel"], "outbound_options": [t.model_dump(mode="json") for t in out],
                  "return_options": [t.model_dump(mode="json") for t in back], "itinerary": None,
                  "budget": offer["budget"]}
        if offer["hotel"]["id"] not in {h["id"] for h in state["hotel_options"]}:
            update["hotel_options"] = [offer["hotel"], *state["hotel_options"]]
        return Command(update=update | {"messages": messages}, goto="fetch_weather")
    if action == "keep":
        if reply.get("choice"):
            messages.append(user("Keep my plan"))
        return Command(update={"budget_accepted": True, "messages": messages}, goto="fetch_weather")
    if action == "increase":
        amount = int((reply.get("choice") or {}).get("amount") or cost.total)
        d.budget = amount
        messages.append(user(f"Increase my budget to {money(amount)}"))
        return Command(update={"details": d.model_dump(mode="json"), "messages": messages, **clear("budget")},
                       goto="check_details")
    return Command(update={"messages": messages + [say("Choose one of the options, or tell me what to change.")]},
                   goto="optimise_budget")


# ---------------------------------------------------------------------------------------------
# 5. Weather, local knowledge, itinerary
# ---------------------------------------------------------------------------------------------

async def fetch_weather(state: TripState, runtime: Runtime[Deps]) -> dict:
    d = details_of(state)
    _, dst = cities_of(d)
    s = runtime.context.settings
    weather = await get_weather(dst, d.start_date, d.end_date, runtime.context.today(), s.weather_mode,
                                s.open_meteo_url)
    return {"weather": weather.model_dump(mode="json"), "stage": "itinerary"}


async def retrieve_knowledge(state: TripState, runtime: Runtime[Deps]) -> dict:
    d = details_of(state)
    _, dst = cities_of(d)
    kb = runtime.context.kb
    if not kb:
        return {"knowledge": []}
    query = f"Best things to do and eat in {dst.name}"
    if d.interests:
        query += f" for someone who likes {', '.join(d.interests)}"
    passages = await _search(kb, dst.id, query, 4)
    tips = await _search(kb, dst.id, f"Getting around {dst.name} and staying safe", 2)
    seen, unique = set(), []
    for p in passages + tips:
        if p.text not in seen:
            seen.add(p.text)
            unique.append({"text": p.text, "section": p.section, "source": p.source, "score": p.score})
    return {"knowledge": unique}


async def write_itinerary(state: TripState, runtime: Runtime[Deps]) -> dict:
    if state.get("itinerary") and not state.get("feedback"):
        return {}
    d = details_of(state)
    o, dst = cities_of(d)
    out, back = TransportOption(**state["outbound"]), TransportOption(**state["inbound"])
    from app.knowledge import Passage

    notes = [Passage(**p) for p in state.get("knowledge", [])]
    facts = itinerary.facts(d, o, dst, out, back, HotelOption(**state["hotel"]), Weather(**state["weather"]),
                            notes, state.get("feedback", ""))
    update: dict = {"feedback": ""}
    try:
        plan = await llm.write_itinerary(runtime.context.model, facts)
    except llm.LLMUnavailable as e:
        log.warning("Itinerary writer unavailable: %s", e)
        plan = itinerary.fallback(d, dst, out, back)
        update["messages"] = [say(f"{e} I've drafted the days from my curated sights list instead.")]
    update["itinerary"] = plan.model_dump(mode="json")
    return update


# ---------------------------------------------------------------------------------------------
# 6. Self-correction
# ---------------------------------------------------------------------------------------------

def _plan_issues(state: TripState, today: dt.date) -> tuple[list, Budget | None]:
    d = details_of(state)
    have = all(state.get(k) for k in ("outbound", "inbound", "hotel"))
    recalculated = _cost(state) if have and not missing_details(d) else None
    issues = check_plan(
        d, today,
        TransportOption(**state["outbound"]) if state.get("outbound") else None,
        TransportOption(**state["inbound"]) if state.get("inbound") else None,
        HotelOption(**state["hotel"]) if state.get("hotel") else None,
        Budget(**state["budget"]) if state.get("budget") else None, recalculated,
        bool(state.get("budget_accepted")),
        Itinerary(**state["itinerary"]) if state.get("itinerary") else None)
    return issues, recalculated


def validate_plan(state: TripState, runtime: Runtime[Deps]) -> dict:
    issues, _ = _plan_issues(state, runtime.context.today())
    return {"issues": [i.dict() for i in issues]}


def after_validation(state: TripState) -> Literal["correct_plan", "review"]:
    return "correct_plan" if state.get("issues") else "review"


def correct_plan(state: TripState, runtime: Runtime[Deps]) -> Command[Literal[
        "check_details", "optimise_budget", "write_itinerary", "validate_plan", "review"]]:
    """Fix what is safe to fix, ask about the rest; at most `max_corrections` automatic rounds."""
    issues = state["issues"]
    ask = [i for i in issues if i["fix"] == "ask"]
    if ask:
        first = ask[0]
        message = say(f"I double-checked the plan and found a problem: {first['message']} Let's sort that out.")
        if first["code"] == "over_budget":
            return Command(update={"messages": [message]}, goto="optimise_budget")
        update: dict = {"messages": [message]}
        if first["code"] in ("transport_dates", "transport_order", "missing_transport"):
            update |= {"outbound_options": [], "return_options": []} | clear("transport")
        return Command(update=update, goto="check_details")

    attempts = state.get("corrections", 0)
    if attempts >= runtime.context.settings.max_corrections:
        left = "; ".join(i["message"] for i in issues)
        return Command(update={"messages": [say(f"Heads-up: I couldn't fully fix this automatically: {left}")]},
                       goto="review")

    d = details_of(state)
    update = {"corrections": attempts + 1}
    fixed, rewrite = [], []
    plan = Itinerary(**state["itinerary"]) if state.get("itinerary") else None
    for issue in issues:
        code = issue["code"]
        if code == "budget_stale":
            update["budget"] = _cost(state).model_dump(mode="json")
            fixed.append("recalculated the budget for the current plan")
        elif code == "itinerary_dates" and plan:
            for i, day in enumerate(plan.days):
                day.day, day.date = i + 1, d.start_date + dt.timedelta(days=i)
            fixed.append("re-dated the itinerary days")
        elif code == "itinerary_length" and plan and len(plan.days) > d.nights + 1:
            plan.days = plan.days[: d.nights + 1]
            fixed.append("trimmed the extra itinerary days")
        else:
            rewrite.append(issue["message"])
    if plan is not None:
        update["itinerary"] = plan.model_dump(mode="json")
    note = f"Self-check: {'; '.join(fixed)}." if fixed else None
    if rewrite:
        update |= {"itinerary": None, "feedback": "\n".join(f"- {m}" for m in rewrite)}
        note = (note + " " if note else "Self-check: ") + "rewriting the itinerary to fix: " + "; ".join(rewrite)
        return Command(update=update | {"messages": [say(note)]}, goto="write_itinerary")
    return Command(update=update | ({"messages": [say(note)]} if note else {}), goto="validate_plan")


# ---------------------------------------------------------------------------------------------
# 7. Review and booking
# ---------------------------------------------------------------------------------------------

async def review(state: TripState, runtime: Runtime[Deps]) -> Command[Literal["review", "check_details",
                                                                           "save_booking"]]:
    cost = Budget(**state["budget"])
    message = f"Here is your trip: {money(cost.total)} in total. Shall I book it?"
    reply = interrupt({"kind": "review", "message": message,
                       "warnings": [i["message"] for i in state.get("issues", [])]})
    messages = [say(message)]
    action = (reply.get("choice") or {}).get("action")
    if reply.get("text"):
        messages.append(user(reply["text"]))
        turn, cmd = await read_text(state, runtime, reply["text"],
                                    "Review: confirm the booking, or change the hotel or transport.", "review")
        if cmd:
            cmd.update["messages"] = messages + cmd.update.get("messages", [])
            return cmd
        action = {"confirm": "confirm", "decline": "decline"}.get(turn.intent)
    labels = {"confirm": "Confirm booking", "change_hotel": "Change hotel", "change_transport": "Change transport"}
    if reply.get("choice") and action in labels:
        messages.append(user(labels[action]))
    if action == "confirm":
        return Command(update={"messages": messages}, goto="save_booking")
    if action == "change_hotel":
        return Command(update={"messages": messages, **clear("hotel")}, goto="check_details")
    if action == "change_transport":
        d = details_of(state)
        d.mode = None
        return Command(update={"messages": messages, "details": d.model_dump(mode="json"), **clear("mode")},
                       goto="check_details")
    return Command(update={"messages": messages + [say(
        "No problem. Tell me what to change (dates, budget, hotel, transport), or confirm when ready.")]},
        goto="review")


async def save_booking(state: TripState, runtime: Runtime[Deps]) -> Command[Literal["__end__"]]:
    d = details_of(state)
    thread_id = get_config()["configurable"]["thread_id"]
    plan = {k: state.get(k) for k in ("outbound", "inbound", "hotel", "budget", "itinerary", "weather")}
    booking = await bookings.create_booking(runtime.context.sessions, state["user_id"], thread_id, d, plan,
                                            state["budget"]["total"])
    o, dst = cities_of(d)
    text = (f"🎉 Booked! Your booking ID is **{booking['id']}**: {o.name} → {dst.name}, "
            f"{d.start_date:%d %b} – {d.end_date:%d %b}, {money(booking['total'])}. "
            "You'll find it under My bookings.")
    return Command(update={"booking": booking, "stage": "booked", "messages": [say(text)]}, goto=END)
