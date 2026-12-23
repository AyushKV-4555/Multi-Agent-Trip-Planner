"""Guided booking: the traveller makes every choice, step by step, like on a booking site.

    plan mode   "Let me choose each step" or "Plan everything for me"
    per direction (there, then back):
        mode        flight / train / bus, each with its real "from ₹X" and fastest time
        class       Saver/Flexi, SL/3A/2A/1A/CC/EC, or the bus type, with availability
        journey     3-4 options as cards (recommended, cheapest, fastest), "show more", sort

One search per direction covers every mode and class; the steps only filter it. The mode step
is always shown (unless the traveller named a mode): a mode with nothing on the chosen day is
shown as unavailable, with the nearest dates that have it. A class the traveller already named
("3A") is used without asking, and the reply says so. Choices are locked: the replanner never
overrides them.

This module builds the questions; app/graph/planner.py runs the steps.
"""

import datetime as dt
import re
from typing import Literal

from pydantic import BaseModel, Field

from app.agents.conversation import ChoiceOption, PendingKind, PendingQuestion
from app.domain.common import TransportMode
from app.domain.plan import Journey
from app.domain.trip import TripRequest

Direction = Literal["outbound", "return"]
Sort = Literal["best", "cheapest", "fastest"]
PAGE = 4  # journeys per page, like the first screen of a booking site

MODE_INFO = {
    TransportMode.FLIGHT: ("Flight", "✈️"),
    TransportMode.TRAIN: ("Train", "🚆"),
    TransportMode.BUS: ("Bus", "🚌"),
}
PLURAL = {TransportMode.FLIGHT: "flights", TransportMode.TRAIN: "trains", TransportMode.BUS: "buses"}
# Order shown in the class step, cheapest kind first.
CLASS_INFO: dict[str, tuple[str, str]] = {
    "saver": ("Economy Saver", "The lowest fare"),
    "flexi": ("Economy Flexi", "A higher fare with more generous changes and refunds"),
    "SL": ("Sleeper (SL)", "Non-AC berths, the cheapest way to travel overnight"),
    "3A": ("AC 3-tier (3A)", "AC berths, six to a bay: the popular choice"),
    "CC": ("AC Chair Car (CC)", "AC reclining seats, for day trains"),
    "2A": ("AC 2-tier (2A)", "AC berths, four to a bay, with curtains"),
    "EC": ("Executive Chair Car (EC)", "Wider AC seats on premium day trains"),
    "1A": ("AC First Class (1A)", "Lockable cabins of two or four berths"),
    "non_ac_seater": ("Non-AC Seater", "The cheapest bus seats"),
    "non_ac_sleeper": ("Non-AC Sleeper", "Berths without air conditioning"),
    "ac_seater": ("AC Seater", "Air-conditioned seats"),
    "volvo_ac": ("Volvo AC", "Multi-axle AC coach, smoother on long routes"),
    "ac_sleeper": ("AC Sleeper", "Air-conditioned berths for overnight journeys"),
}
SORT_LABEL = {"best": "Recommended first", "cheapest": "Cheapest first", "fastest": "Fastest first"}


class Guided(BaseModel):
    """Where a guided booking stands. Lives in the conversation state (checkpointed)."""
    mode: Literal["guided", "auto"] | None = None
    direction: Direction = "outbound"
    modes: dict[str, TransportMode] = Field(default_factory=dict)   # direction -> mode
    classes: dict[str, str] = Field(default_factory=dict)            # direction -> class
    picks: dict[str, str] = Field(default_factory=dict)              # direction -> journey id
    page: int = 0
    sort: Sort = "best"
    rechoose: bool = False        # the return's mode/class is being chosen, not copied
    wanted_class: str | None = None  # from the traveller's own words ("3A", "flexi")
    searched: dict[str, str] = Field(default_factory=dict)          # direction -> search key

    @property
    def active(self) -> bool:
        return self.mode == "guided"

    def reset(self, direction: str, *, keep_choices: bool = True) -> None:
        """Re-open a direction (and the return after the outbound)."""
        dirs = ["outbound", "return"] if direction == "outbound" else ["return"]
        for d in dirs:
            self.picks.pop(d, None)
            if not keep_choices:
                self.modes.pop(d, None)
                self.classes.pop(d, None)
        self.direction = dirs[0]  # type: ignore[assignment]
        self.page = 0


# --------------------------------------------------------------- the traveller's words

_CLASS_WORDS = [
    (r"\b(1a|first ac|ac first( class)?|1st ac)\b", "1A"),
    (r"\b(2a|2ac|2 ?tier|two[- ]tier|ac 2[- ]?tier)\b", "2A"),
    (r"\b(3a|3ac|3 ?tier|three[- ]tier|ac 3[- ]?tier|third ac)\b", "3A"),
    (r"\bchair car\b|\bcc\b", "CC"),
    (r"\bexecutive( chair)?\b", "EC"),
    (r"\bvolvo\b", "volvo_ac"),
    (r"\bac sleeper bus\b|\bsleeper bus\b", "ac_sleeper"),
    (r"\bsleeper\b|\bsl class\b", "SL"),
    (r"\bflexi\b", "flexi"),
    (r"\bsaver\b", "saver"),
]


def detect_class(text: str) -> str | None:
    """A travel class named in plain words. Deterministic: no model call for this."""
    t = text.lower()
    for pattern, cls in _CLASS_WORDS:
        if re.search(pattern, t):
            return cls
    return None


def search_key(r: TripRequest, direction: str) -> str:
    """What a direction's search depends on; a change means searching again."""
    date = r.start_date if direction == "outbound" else r.end_date
    return "|".join(map(str, (r.origin_city_id, r.destination_city_id, date, r.travellers.total,
                              sorted(m.value for m in r.preferences.avoid_modes))))


# ------------------------------------------------------------------------ questions

def plan_mode_question(summary: str) -> PendingQuestion:
    return PendingQuestion(kind=PendingKind.CHOICE, text="How would you like to plan this trip?", options=[
        ChoiceOption(label="Let me choose each step", action="plan:guided",
                     description="Pick the travel mode, class and journeys yourself. "
                                 "I'll show the best options at every step.",
                     card={"kind": "plan_mode", "icon": "steps", "summary": summary,
                           "recommended": True}),
        ChoiceOption(label="Plan everything for me", action="plan:auto",
                     description="I'll choose the best combination within your budget and show "
                                 "the full plan for you to approve.",
                     card={"kind": "plan_mode", "icon": "magic", "summary": summary}),
    ])


def _dur(minutes: int) -> str:
    return f"{minutes // 60}h {minutes % 60:02d}m"


def modes_available(journeys: list[Journey]) -> list[TransportMode]:
    """Modes in order of their best option's score."""
    out: list[TransportMode] = []
    for j in sorted(journeys, key=lambda j: -j.score):
        if j.main_mode not in out:
            out.append(j.main_mode)
    return out


Alternatives = dict[TransportMode, list[tuple[dt.date, int]]]  # mode -> (date, from price)


def redate_option(direction: str, mode: TransportMode | None, day: dt.date, price: int
                  ) -> ChoiceOption:
    name = MODE_INFO[mode][0] if mode else "Travel"
    leg = "there" if direction == "outbound" else "back"
    return ChoiceOption(
        label=f"{name} {leg} on {day:%a %d %b} (from ₹{price:,})",
        action=f"redate:{direction}:{mode.value if mode else 'any'}:{day.isoformat()}",
        card={"kind": "redate", "mode": mode.value if mode else None, "date": day.isoformat(),
              "from_price": price, "label": f"{day:%a %d %b}"})


def mode_question(journeys: list[Journey], direction: str, route: str, date: dt.date,
                  unavailable: Alternatives | None = None) -> PendingQuestion:
    modes = modes_available(journeys)
    options = []
    for i, mode in enumerate(modes):
        js = [j for j in journeys if j.main_mode is mode]
        name, icon = MODE_INFO.get(mode, (mode.value.title(), "🚗"))
        cheapest = min(j.total_cost for j in js)
        fastest = min(j.door_to_door_minutes for j in js)
        options.append(ChoiceOption(
            label=name + (" (recommended)" if i == 0 else ""), action=f"mode:{direction}:{mode.value}",
            description=f"from ₹{cheapest:,} · fastest {_dur(fastest)} door to door · "
                        f"{len(js)} option{'s' if len(js) != 1 else ''}",
            card={"kind": "mode", "mode": mode.value, "icon": icon, "name": name,
                  "from_price": cheapest, "fastest_minutes": fastest, "count": len(js),
                  "recommended": i == 0 and len(modes) > 1, "available": True}))
    for mode, alts in (unavailable or {}).items():
        name, icon = MODE_INFO[mode]
        reason = (f"None on {date:%a %d %b}" if alts else
                  f"No {PLURAL[mode]} on this route in the days around {date:%d %b}")
        options.append(ChoiceOption(
            label=f"{name} (not available)", action=f"mode:{direction}:{mode.value}",
            description=reason + (": try " + ", ".join(f"{d:%d %b}" for d, _ in alts) if alts else ""),
            card={"kind": "mode", "mode": mode.value, "icon": icon, "name": name, "count": 0,
                  "available": False, "reason": reason}))
        options += [redate_option(direction, mode, d, p) for d, p in alts]
    leg = "there" if direction == "outbound" else "back"
    return PendingQuestion(kind=PendingKind.CHOICE, options=options,
                           text=f"How would you like to travel {leg} ({route})?")


def classes_available(journeys: list[Journey], mode: TransportMode) -> list[str]:
    found = {j.booking_ref.option for j in journeys if j.main_mode is mode and j.booking_ref}
    return [c for c in CLASS_INFO if c in found] + sorted(found - set(CLASS_INFO))


def class_question(journeys: list[Journey], direction: str, mode: TransportMode) -> PendingQuestion:
    options = []
    for cls in classes_available(journeys, mode):
        js = [j for j in journeys if j.main_mode is mode and j.booking_ref and j.booking_ref.option == cls]
        name, about = CLASS_INFO.get(cls, (cls, ""))
        cheapest = min(js, key=lambda j: j.total_cost)
        confirmed = sum(1 for j in js if j.min_confirm_probability >= 0.999)
        policy = cheapest.booking_ref.policy.summary if cheapest.booking_ref else ""
        options.append(ChoiceOption(
            label=name, action=f"class:{direction}:{cls}",
            description=f"from ₹{cheapest.total_cost:,} · {len(js)} option{'s' if len(js) != 1 else ''}"
                        + (f", {confirmed} with confirmed seats" if mode is TransportMode.TRAIN else ""),
            card={"kind": "class", "mode": mode.value, "class": cls, "name": name, "about": about,
                  "from_price": cheapest.total_cost, "count": len(js), "confirmed": confirmed,
                  "policy": policy}))
    noun = {TransportMode.FLIGHT: "fare", TransportMode.TRAIN: "class"}.get(mode, "bus type")
    return PendingQuestion(kind=PendingKind.CHOICE, options=options,
                           text=f"Which {noun} would you like?")


def rank(journeys: list[Journey], sort: Sort, budget: int | None) -> list[Journey]:
    if sort == "cheapest":
        return sorted(journeys, key=lambda j: (j.total_cost, j.door_to_door_minutes))
    if sort == "fastest":
        return sorted(journeys, key=lambda j: (j.door_to_door_minutes, j.total_cost))
    # Recommended: the agent's score, but one-way fares over half the budget go last.
    heavy = (lambda j: j.total_cost > budget / 2) if budget else (lambda j: False)
    return sorted(journeys, key=lambda j: (heavy(j), -j.score))


def journey_tags(j: Journey, pool: list[Journey]) -> list[str]:
    if len(pool) < 2:
        return []
    tags = []
    if j is max(pool, key=lambda x: x.score):
        tags.append("Recommended")
    if j.total_cost == min(x.total_cost for x in pool):
        tags.append("Cheapest")
    if j.door_to_door_minutes == min(x.door_to_door_minutes for x in pool):
        tags.append("Fastest")
    return tags


def journey_label(j: Journey) -> str:
    main = [leg for leg in j.legs if leg.mode is not TransportMode.CAB]
    return (f"{' + '.join(leg.carrier for leg in main)} · {main[0].departure:%H:%M} → "
            f"{main[-1].arrival:%H:%M} · {_dur(j.door_to_door_minutes)} · ₹{j.total_cost:,}")


def journey_question(pool: list[Journey], g: Guided, direction: str, budget: int | None,
                     *, can_change_mode: bool, can_change_class: bool, same_as_outbound: bool
                     ) -> PendingQuestion:
    ranked = rank(pool, g.sort, budget)
    page = ranked[g.page * PAGE:(g.page + 1) * PAGE]
    options = [ChoiceOption(
        label=journey_label(j), action=f"pick:{direction}:{j.id}",
        description=j.booking_ref.policy.summary if j.booking_ref else "",
        card={"kind": "journey", "journey": j.model_dump(mode="json"), "tags": journey_tags(j, pool),
              "budget_pct": round(100 * j.total_cost / budget) if budget else None,
              "class_name": CLASS_INFO.get(j.booking_ref.option, (j.booking_ref.option,))[0]
              if j.booking_ref else None,
              "policy": j.booking_ref.policy.summary if j.booking_ref else None})
        for j in page]

    def control(label: str, action: str) -> ChoiceOption:
        return ChoiceOption(label=label, action=action, card={"kind": "control"})

    if len(ranked) > (g.page + 1) * PAGE:
        options.append(control(f"Show more ({len(ranked) - (g.page + 1) * PAGE} more)",
                               f"more:{direction}"))
    options += [control(SORT_LABEL[s], f"sort:{direction}:{s}") for s in SORT_LABEL if s != g.sort]
    if can_change_class:
        options.append(control("Change class", f"rechoose:{direction}:class"))
    if can_change_mode or same_as_outbound:
        options.append(control("Different travel mode" if not same_as_outbound
                               else "Different mode or class for the return",
                               f"rechoose:{direction}:mode"))
    leg = "there" if direction == "outbound" else "back"
    first = ranked[0]
    noun = MODE_INFO.get(first.main_mode, (first.main_mode.value,))[0].lower()
    found = f"{len(ranked)} {PLURAL.get(first.main_mode, noun) if len(ranked) != 1 else noun} found"
    if len(ranked) > PAGE:
        found += f", showing {g.page * PAGE + 1}–{g.page * PAGE + len(page)}"
    return PendingQuestion(kind=PendingKind.CHOICE, options=options,
                           text=f"Pick your journey {leg}: {found}.")
