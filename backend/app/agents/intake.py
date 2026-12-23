"""Intake agent: turn free text into a validated TripRequest, or ask what's missing.

Division of labour:
  LLM  -> extracts only what the user said (TripDetailsExtraction), incl. relative dates.
  Code -> resolves cities, repairs and validates dates, merges with what we already know,
          decides what is missing, and words the question from templates (never invented).
"""

import datetime as dt
import json
import logging
import re
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.agents.conversation import PendingKind, PendingQuestion
from app.domain.common import TransportMode
from app.domain.trip import DietaryPreference, Pace, TravelStyle, TripRequest
from app.llm.base import LLM, LLMError, Message
from app.services.places import PlaceDirectory

log = logging.getLogger(__name__)

MAX_TRIP_DAYS = 21
MAX_DAYS_AHEAD = 365
AREA_TAGS = ("beach", "nightlife", "quiet", "central", "near_station", "old_city", "heritage",
             "lake", "riverside", "sea_view", "mountain_view", "upscale", "budget", "shopping",
             "family", "backwaters", "houseboat", "resort", "scenic", "business", "north_goa",
             "south_goa")


class Intent(StrEnum):
    PLAN_TRIP = "plan_trip"          # new trip or adding details to the one being planned
    QUESTION = "question"            # asks about the destination/travel, changes nothing
    APPROVE = "approve"              # accepts the proposed plan
    CANCEL = "cancel"                # cancel the booked trip or part of it
    GREETING = "greeting"
    OFF_TOPIC = "off_topic"          # not about domestic trip planning


class Adjustment(StrEnum):
    """Changes relative to the proposed plan that can't be expressed as a new field value."""
    CHEAPER_HOTEL = "cheaper_hotel"
    BETTER_HOTEL = "better_hotel"
    DIFFERENT_HOTEL = "different_hotel"
    CHEAPER_TRANSPORT = "cheaper_transport"
    FASTER_TRANSPORT = "faster_transport"


class CancelPart(StrEnum):
    OUTBOUND = "outbound"
    RETURN = "return"
    STAY = "stay"


class TripDetailsExtraction(BaseModel):
    """Only what the user's latest message states (or clearly implies). Unknown = null."""

    model_config = ConfigDict(validate_default=True)

    intent: Intent = Field(description="plan_trip for anything about the trip, including answers "
                                       "to questions; greeting for hello/thanks only; off_topic otherwise")
    origin: str | None = Field(None, description="Origin city exactly as the user wrote it")
    destination: str | None = Field(None, description="Destination exactly as written")
    start_date: dt.date | None = Field(None, description="ISO date the trip starts")
    end_date: dt.date | None = Field(None, description="ISO date of the return journey")
    duration_days: int | None = Field(None, ge=1, le=60, description="e.g. '4 days' -> 4")
    nights: int | None = Field(None, ge=0, le=60, description="e.g. '3 nights' -> 3")
    adults: int | None = Field(None, ge=0, le=9)
    children: int | None = Field(None, ge=0, le=6)
    seniors: int | None = Field(None, ge=0, le=6, description="Only if described as elderly/senior")
    budget_total: int | None = Field(None, ge=0, description="INR for the whole group. 40k=40000, "
                                                             "1.5 lakh=150000")
    budget_per_person: int | None = Field(None, ge=0, description="INR if stated per person")
    no_budget: bool | None = Field(None, description="True if the user says there is no budget limit")
    style: TravelStyle | None = None
    pace: Pace | None = None
    diet: DietaryPreference | None = None
    # Lists are nullable in the schema: models often send null for "not mentioned", and Groq's
    # tool-call validation rejects null for a plain array. Normalised to [] below.
    interests: list[str] | None = Field(None, description="e.g. history, beaches, food, nature, adventure")
    preferred_modes: list[TransportMode] | None = None
    avoid_modes: list[TransportMode] | None = Field(None, description="e.g. 'no flights' -> ['flight']")
    hotel_area_tags: list[str] | None = Field(None, description=f"Subset of: {', '.join(AREA_TAGS)}")
    min_hotel_stars: int | None = Field(None, ge=1, le=5)
    one_way: bool | None = None
    selected_option: int | None = Field(None, description="1-based option number if the user picked "
                                                          "one of the options offered")

    adjustments: list[Adjustment] | None = Field(
        None, description="Only for changes to the proposed plan, e.g. 'a cheaper hotel'")
    cancel_parts: list[CancelPart] | None = Field(
        None, description="With intent=cancel: which bookings; null or empty = the whole trip")

    @field_validator("interests", "preferred_modes", "avoid_modes", "hotel_area_tags", "adjustments",
                     "cancel_parts")
    @classmethod
    def _none_to_empty(cls, v):
        return v or []


class IntakeStatus(StrEnum):
    READY = "ready"
    CLARIFY = "clarify"
    QUESTION = "question"
    APPROVE = "approve"
    CANCEL = "cancel"
    ACTION = "action"      # picked an option that maps to a graph action (see ChoiceOption.action)
    GREETING = "greeting"
    OFF_TOPIC = "off_topic"


class IntakeResult(BaseModel):
    status: IntakeStatus
    request: TripRequest
    travellers_confirmed: bool
    reply: str | None = None
    pending: PendingQuestion | None = None
    changed_fields: list[str] = Field(default_factory=list)
    adjustments: list[Adjustment] = Field(default_factory=list)
    question_city_ids: list[str] = Field(default_factory=list)
    action: str | None = None
    cancel_parts: list[str] = Field(default_factory=list)


SYSTEM_PROMPT = """You extract trip-planning details for a domestic India trip planner.
Today is {today} ({weekday}). Resolve relative dates ("next Friday", "15th Jan", "this weekend")
against today; a date without a year means its next occurrence.

Already known about this trip (JSON): {known}
A plan has been proposed to the user: {has_plan}
{pending}
Rules:
- Extract ONLY what the latest user message states or clearly implies. Leave everything else null.
- Keep city names as the user wrote them; do not correct or translate them.
- "me and my wife" = 2 adults; "family of 4 with 2 kids" = 2 adults + 2 children; "solo" = 1 adult.
- "4 days" -> duration_days=4. "3 nights" -> nights=3.
- Money is INR: "40k" = 40000, "1.5 lakh" = 150000. Per-person amounts go in budget_per_person.
- If the user answers an offered option ("option 2", "the cheaper one", "go with the 16th"),
  set selected_option to its number. A plain "yes"/"confirm"/"go ahead" to a yes/no question
  picks option 1; "no"/"keep it" picks the option that keeps things as they are.
- Relative changes to a proposed plan go in adjustments: "cheaper hotel" -> cheaper_hotel,
  "nicer/better hotel" -> better_hotel, "another hotel" -> different_hotel,
  "cheaper flights/travel" -> cheaper_transport, "faster/shorter journey" -> faster_transport.
- intent: plan_trip for giving or changing trip details; question for a question about the
  destination or travel that changes nothing ("is it safe?", "do I need a permit?", "what to
  eat?"); approve only if a plan was proposed and the user accepts it ("looks good", "book it",
  "go ahead"); cancel to cancel a booked trip or part of it ("cancel my trip", "cancel the
  hotel" -> cancel_parts=[stay], "cancel the return train" -> [return]); greeting for pure
  hello/thanks; off_topic for anything unrelated to travel in India."""


def _known_summary(r: TripRequest, travellers_confirmed: bool) -> str:
    data = r.model_dump(mode="json", exclude_defaults=True)
    if not travellers_confirmed:
        data.pop("travellers", None)
    return json.dumps(data) if data else "{}"


def _pending_text(p: PendingQuestion | None) -> str:
    if p is None:
        return ""
    lines = [f"\nThe assistant just asked: {p.text!r}"]
    for i, o in enumerate(p.options, 1):
        lines.append(f"  Option {i}: {o.label}")
    return "\n".join(lines) + "\n"


_YEAR = re.compile(r"\b20\d{2}\b")
# Short replies the model sometimes misreads as "plan_trip, nothing extracted". Checked in code
# after the model, so a plain "approve" or "2" can never be lost.
_YES = re.compile(r"^\s*(yes|yep|yeah|sure|ok(ay)?|confirm(ed)?|go ahead|do it|approved?|book( it)?|"
                  r"looks good|try again|retry)[\s.!]*$", re.I)
_NUMBER = re.compile(r"^\s*(?:option\s*)?#?(\d)[\s.!]*$", re.I)


def correct_short_reply(ex: "TripDetailsExtraction", text: str, pending: PendingQuestion | None,
                        has_plan: bool) -> "TripDetailsExtraction":
    options = pending.options if pending else []
    if options and ex.selected_option is None and (m := _NUMBER.match(text)):
        return ex.model_copy(update={"selected_option": int(m.group(1))})
    # The whole message is a yes-word, so anything else the model extracted came from the history
    # (seen live: "approve" re-extracting the trip's cities and dates), not from the user.
    if ex.intent in (Intent.PLAN_TRIP, Intent.GREETING, Intent.APPROVE) and _YES.match(text):
        if any(o.action for o in options):
            return TripDetailsExtraction(intent=Intent.PLAN_TRIP, selected_option=1)
        if has_plan and not options:
            return TripDetailsExtraction(intent=Intent.APPROVE)
    return ex


def repair_year(date: dt.date | None, user_text: str, today: dt.date) -> dt.date | None:
    """Models often get the year wrong (seen: Jan 2026 when 'today' is Dec 2026). If the user
    didn't write a year and the date is in the past, roll it forward to the next occurrence."""
    if date is None or date >= today or _YEAR.search(user_text):
        return date
    while date < today:
        try:
            date = date.replace(year=date.year + 1)
        except ValueError:  # 29 Feb
            date = date.replace(year=date.year + 1, day=28)
    return date


class IntakeAgent:
    def __init__(self, llm: LLM, places: PlaceDirectory) -> None:
        self._llm = llm
        self._places = places

    async def handle(self, *, user_text: str, history: list[Message], request: TripRequest,
                     travellers_confirmed: bool, pending: PendingQuestion | None,
                     today: dt.date, has_plan: bool = False, choice: int | None = None
                     ) -> IntakeResult:
        if choice is not None and pending and 1 <= choice <= len(pending.options):
            # A click on an option card: the answer is already structured, so no model call.
            return await self._resolve(TripDetailsExtraction(intent=Intent.PLAN_TRIP,
                                                             selected_option=choice),
                                       user_text, request, travellers_confirmed, pending, today)
        system = SYSTEM_PROMPT.format(
            today=today.isoformat(), weekday=today.strftime("%A"), has_plan="yes" if has_plan else "no",
            known=_known_summary(request, travellers_confirmed), pending=_pending_text(pending))
        try:
            ex = await self._llm.structured(TripDetailsExtraction, system,
                                            [*history[-6:], ("user", user_text)])
        except LLMError as e:
            log.warning("intake extraction failed: %s", e)
            # Without the model, short replies ("approve", "yes", "2") still work: they need no
            # language understanding. Anything else gets an honest "try again".
            blank = TripDetailsExtraction(intent=Intent.PLAN_TRIP)
            ex = correct_short_reply(blank, user_text, pending, has_plan)
            if ex is blank:
                return IntakeResult(status=IntakeStatus.CLARIFY, request=request,
                                    travellers_confirmed=travellers_confirmed, pending=pending,
                                    reply=LLM_DOWN)
        ex = correct_short_reply(ex, user_text, pending, has_plan)
        return await self._resolve(ex, user_text, request, travellers_confirmed, pending, today)

    async def _resolve(self, ex: TripDetailsExtraction, user_text: str, request: TripRequest,
                       travellers_confirmed: bool, pending: PendingQuestion | None,
                       today: dt.date) -> IntakeResult:
        # An option that stands for an action (accept a new price, confirm a cancellation, pick a
        # replacement train...) is resolved here; the graph carries it out.
        actions = [o.action for o in pending.options] if pending else []
        if any(actions):
            idx = (ex.selected_option or 0) - 1
            if not 0 <= idx < len(actions) and ex.intent is Intent.APPROVE:
                idx = 0  # "go ahead" to an action question = the first (affirmative) option
            if 0 <= idx < len(actions) and actions[idx]:
                return IntakeResult(status=IntakeStatus.ACTION, request=request,
                                    travellers_confirmed=travellers_confirmed, pending=pending,
                                    action=actions[idx])
        if ex.intent is Intent.CANCEL:
            return IntakeResult(status=IntakeStatus.CANCEL, request=request,
                                travellers_confirmed=travellers_confirmed, pending=pending,
                                # every part named = the whole trip
                                cancel_parts=[] if set(ex.cancel_parts) == set(CancelPart)
                                else [p.value for p in ex.cancel_parts])
        if ex.intent is Intent.GREETING and not _has_details(ex):
            return IntakeResult(status=IntakeStatus.GREETING, request=request,
                                travellers_confirmed=travellers_confirmed, pending=pending,
                                reply=GREETING)
        if ex.intent is Intent.QUESTION and not _has_details(ex, include_places=False):
            cities = []
            for text in (ex.destination, ex.origin):
                res = self._places.resolve_city(text) if text else None
                if res and res.best and not res.ambiguous:
                    cities.append(res.best.city.id)
            if not cities and request.destination_city_id:
                cities = [request.destination_city_id]
            return IntakeResult(status=IntakeStatus.QUESTION, request=request,
                                travellers_confirmed=travellers_confirmed, pending=pending,
                                question_city_ids=cities)
        if ex.intent is Intent.APPROVE and not _has_details(ex):
            return IntakeResult(status=IntakeStatus.APPROVE, request=request,
                                travellers_confirmed=travellers_confirmed, pending=pending)
        if ex.intent is Intent.OFF_TOPIC and not _has_details(ex):
            return IntakeResult(status=IntakeStatus.OFF_TOPIC, request=request,
                                travellers_confirmed=travellers_confirmed, pending=pending,
                                reply=OFF_TOPIC)

        return self._merge_and_validate(ex, user_text, request, travellers_confirmed, pending, today)

    # ------------------------------------------------------------------ merging

    def _merge_and_validate(self, ex: TripDetailsExtraction, user_text: str, request: TripRequest,
                            travellers_confirmed: bool, pending: PendingQuestion | None,
                            today: dt.date) -> IntakeResult:
        data = request.model_dump()
        changed: list[str] = []
        problems: list[str] = []

        def set_field(path: str, value) -> None:
            target = data
            *parents, leaf = path.split(".")
            for p in parents:
                target = target[p]
            if target.get(leaf) != value:
                target[leaf] = value
                changed.append(path)

        # An option picked from a previous question applies its patch first.
        if pending and pending.options and ex.selected_option:
            idx = ex.selected_option - 1
            if 0 <= idx < len(pending.options):
                for k, v in pending.options[idx].patch.items():
                    set_field(k, v)
                # Normalise JSON-ish patch values (ISO date strings...) into real types.
                data = TripRequest.model_validate(data).model_dump()

        # Cities
        for field, text in (("origin_city_id", ex.origin), ("destination_city_id", ex.destination)):
            if not text:
                continue
            res = self._places.resolve_city(text)
            if res.best and not res.ambiguous:
                set_field(field, res.best.city.id)
            elif res.best and res.ambiguous:
                names = " or ".join(m.city.name for m in (res.best, *res.alternatives))
                problems.append(f"Did you mean {names} for “{text}”?")
            else:
                problems.append(self._unknown_city_message(text))

        # Dates: repair the year, derive end from duration, then sanity-check.
        start = repair_year(ex.start_date, user_text, today)
        end = repair_year(ex.end_date, user_text, today)
        if start:
            set_field("start_date", start)
        base_start = start or data.get("start_date")
        if end:
            if base_start and end < base_start and not _YEAR.search(user_text):
                end = end.replace(year=end.year + 1)
            set_field("end_date", end)
        elif base_start and (ex.nights is not None or ex.duration_days):
            nights = ex.nights if ex.nights is not None else max(ex.duration_days - 1, 0)
            set_field("end_date", base_start + dt.timedelta(days=nights))

        # Travellers
        if any(v is not None for v in (ex.adults, ex.children, ex.seniors)):
            adults = ex.adults if ex.adults is not None else (
                data["travellers"]["adults"] if travellers_confirmed else 0)
            seniors = ex.seniors if ex.seniors is not None else data["travellers"]["seniors"]
            children = ex.children if ex.children is not None else data["travellers"]["children"]
            if adults + seniors == 0:
                adults = 1  # someone has to travel with the children
            set_field("travellers", {"adults": adults, "children": children, "seniors": seniors})
            travellers_confirmed = True

        # Budget and preferences
        people = sum(data["travellers"].values())
        if ex.budget_total:
            set_field("budget_total", ex.budget_total)
        elif ex.budget_per_person:
            set_field("budget_total", ex.budget_per_person * max(people, 1))
        elif ex.no_budget:
            set_field("budget_total", None)
        for name in ("style", "pace", "diet"):
            if getattr(ex, name):
                set_field(f"preferences.{name}", getattr(ex, name))
        if ex.min_hotel_stars:
            set_field("preferences.min_hotel_stars", ex.min_hotel_stars)
        prefs = data["preferences"]
        for name in ("interests", "preferred_modes", "avoid_modes"):
            values = getattr(ex, name)
            if values:
                merged = list(dict.fromkeys([*prefs[name], *values]))
                set_field(f"preferences.{name}", merged)
        tags = [t for t in ex.hotel_area_tags if t in AREA_TAGS]
        if tags:
            set_field("preferences.hotel_area_tags", list(dict.fromkeys(tags)))
        if ex.one_way is not None:
            set_field("one_way", ex.one_way)

        # Validate the merged request.
        try:
            new_request = TripRequest.model_validate(data)
        except ValidationError as e:
            msg = e.errors()[0]["msg"].removeprefix("Value error, ")
            problems.append(_friendly(msg))
            new_request = request
        problems += _date_problems(new_request, today)

        if problems:
            return IntakeResult(status=IntakeStatus.CLARIFY, request=_drop_bad_dates(new_request, today),
                                travellers_confirmed=travellers_confirmed, changed_fields=changed,
                                pending=PendingQuestion(kind=PendingKind.MISSING_INFO,
                                                        text=" ".join(problems)),
                                reply=" ".join(problems))

        question = self._missing_question(new_request, travellers_confirmed)
        if question:
            return IntakeResult(status=IntakeStatus.CLARIFY, request=new_request,
                                travellers_confirmed=travellers_confirmed, changed_fields=changed,
                                pending=PendingQuestion(kind=PendingKind.MISSING_INFO, text=question),
                                reply=question)
        return IntakeResult(status=IntakeStatus.READY, request=new_request,
                            travellers_confirmed=travellers_confirmed, changed_fields=changed,
                            adjustments=ex.adjustments)

    # ---------------------------------------------------------------- questions

    def _missing_question(self, r: TripRequest, travellers_confirmed: bool) -> str | None:
        asks = []
        missing = set(r.missing_fields())
        if "destination_city_id" in missing:
            asks.append("where you'd like to go")
        if "origin_city_id" in missing:
            asks.append("which city you're starting from")
        if "start_date" in missing:
            asks.append("when you want to leave")
        if "end_date" in missing and "start_date" not in missing:
            asks.append("when you'll return (or how many days)")
        elif "end_date" in missing:
            asks.append("how many days the trip is")
        if not travellers_confirmed:
            asks.append("how many people are travelling (adults, children, seniors)")
        if not asks:
            return None
        known = []
        if r.destination_city_id:
            known.append(f"to {self._places.city(r.destination_city_id).name}")
        if r.origin_city_id:
            known.append(f"from {self._places.city(r.origin_city_id).name}")
        lead = f"Great, a trip {' '.join(known)}! " if known else ""
        body = asks[0] if len(asks) == 1 else ", ".join(asks[:-1]) + " and " + asks[-1]
        return f"{lead}Could you tell me {body}?"

    def _unknown_city_message(self, text: str) -> str:
        r = self._places.resolver
        old = r.FUZZY_THRESHOLD
        try:
            r.FUZZY_THRESHOLD = 62.0
            res = r.resolve(text)
        finally:
            r.FUZZY_THRESHOLD = old
        suggestions = [m.city.name for m in ((res.best, *res.alternatives) if res.best else ())]
        msg = (f"I don't cover “{text}” yet; I plan trips between "
               f"{len(self._places.cities)} Indian cities and destinations.")
        if suggestions:
            msg += f" Did you mean {' or '.join(suggestions)}?"
        return msg


def _has_details(ex: TripDetailsExtraction, include_places: bool = True) -> bool:
    places = [ex.origin, ex.destination] if include_places else []
    return any([*places, ex.start_date, ex.end_date, ex.duration_days, ex.adults,
                ex.budget_total, ex.selected_option, ex.adjustments])


def _friendly(msg: str) -> str:
    return {
        "end_date is before start_date": "The return date is before the start date. "
                                         "Could you check the dates?",
        "origin and destination are the same city": "The origin and destination are the same. "
                                                    "Where would you like to go?",
    }.get(msg, f"Something doesn't add up: {msg}.")


def _date_problems(r: TripRequest, today: dt.date) -> list[str]:
    out = []
    if r.start_date and r.start_date < today:
        out.append(f"{r.start_date:%d %b %Y} is in the past. When would you like to travel?")
    elif r.start_date and (r.start_date - today).days > MAX_DAYS_AHEAD:
        out.append("I can plan trips up to a year ahead. Could you pick an earlier date?")
    if r.nights is not None and r.nights + 1 > MAX_TRIP_DAYS:
        out.append(f"I can plan trips of up to {MAX_TRIP_DAYS} days. Could you shorten it?")
    return out


def _drop_bad_dates(r: TripRequest, today: dt.date) -> TripRequest:
    if r.start_date and (r.start_date < today or (r.start_date - today).days > MAX_DAYS_AHEAD
                         or (r.nights or 0) + 1 > MAX_TRIP_DAYS):
        return r.model_copy(update={"start_date": None, "end_date": None})
    return r


LLM_DOWN = ("I can't reach my language model right now, so I can't read that message. Please try "
            "again in a few minutes. Short replies like “approve” or an option number still work.")
GREETING = ("Hi! I plan trips within India: transport, hotel and a day-by-day itinerary. "
            "Tell me where and when, e.g. “4 days in Goa from Lucknow from 15 Jan, 2 adults, "
            "budget 40k”.")
OFF_TOPIC = ("I can only help with planning trips within India. Tell me where you'd like to go, "
             "from where, when, and who's travelling.")
