"""Presenter: turn a TripPlan into the reply the traveller reads.

Two layers:
  * `render_plan` is deterministic markdown generated from the plan. Every number and time
    the traveller sees comes from here, so it can't be hallucinated.
  * `Presenter.summarise` asks the LLM for a short, friendly overview on top. It gets the
    plan as data and must not invent anything. A cheap grounding check rejects a summary
    that quotes a rupee amount or a clock time missing from the plan; then (or if the LLM
    fails) the reply is the deterministic part alone.
"""

import json
import logging
import re
from dataclasses import dataclass

from app.agents.conversation import PendingQuestion
from app.domain.plan import ActivityKind, Journey, Severity, TripPlan
from app.domain.weather import WeatherSource
from app.llm.base import LLM, LLMError
from app.services.places import PlaceDirectory

log = logging.getLogger(__name__)

MODE_ICON = {"flight": "✈️", "train": "🚆", "bus": "🚌", "cab": "🚕"}
SEVERITY_ICON = {Severity.ERROR: "❌", Severity.WARNING: "⚠️", Severity.INFO: "ℹ️"}


def _inr(v: int) -> str:
    return f"₹{v:,}"


def _dur(minutes: int) -> str:
    h, m = divmod(minutes, 60)
    return f"{h}h {m:02d}m" if h else f"{m}m"


def _journey_md(j: Journey, title: str) -> list[str]:
    out = [f"**{title}:** {j.departure:%a %d %b %H:%M} → {j.arrival:%a %d %b %H:%M} "
           f"({_dur(j.door_to_door_minutes)} door to door) · {_inr(j.total_cost)}"]
    for leg in j.legs:
        extra = []
        if leg.booking_class:
            extra.append(leg.booking_class)
        if leg.status and leg.status != "AVAILABLE":
            extra.append(f"{leg.status}, ~{leg.confirm_probability:.0%} confirm")
        tail = f" ({', '.join(extra)})" if extra else ""
        out.append(f"- {MODE_ICON.get(leg.mode.value, '•')} {leg.carrier}: {leg.origin} "
                   f"{leg.departure:%H:%M} → {leg.destination} {leg.arrival:%H:%M}{tail}")
    return out


def render_plan(plan: TripPlan, places: PlaceDirectory) -> str:
    r = plan.request
    o = places.city(r.origin_city_id)
    d = places.city(r.destination_city_id)
    t = r.travellers
    people = f"{t.adults} adult{'s' if t.adults != 1 else ''}"
    if t.children:
        people += f", {t.children} child{'ren' if t.children != 1 else ''}"
    if t.seniors:
        people += f", {t.seniors} senior{'s' if t.seniors != 1 else ''}"

    lines = [f"## {o.name} → {d.name}, {r.start_date:%d %b} – {r.end_date or r.start_date:%d %b %Y}",
             f"{people} · {r.preferences.style.value} style · {r.preferences.pace.value} pace", ""]

    if plan.outbound:
        lines += _journey_md(plan.outbound, "Getting there")
    if plan.return_journey:
        lines += ["", *_journey_md(plan.return_journey, "Coming back")]

    if plan.stay:
        s = plan.stay
        h = s.hotel
        perks = ["breakfast included" if s.room.breakfast_included else "room only",
                 "free cancellation" if s.room.refundable else "non-refundable"]
        lines += ["", f"**Stay:** {h.name} ({h.stars}★, {h.rating}/5 from {h.review_count:,} "
                      f"reviews), {h.area_name}",
                  f"- {s.rooms} × {s.room.room_name}, {s.check_in:%d %b} → {s.check_out:%d %b} "
                  f"({s.nights} night{'s' if s.nights != 1 else ''}) · {_inr(s.total_cost)} · "
                  + ", ".join(perks)]

    if plan.days:
        lines += ["", "### Day by day"]
    for i, day in enumerate(plan.days, 1):
        w = day.weather
        wx = ""
        if w:
            src = "forecast" if w.source is WeatherSource.FORECAST else "typical"
            wx = (f" · {w.condition.value.replace('_', ' ')}, {w.temp_min_c:.0f}–{w.temp_max_c:.0f}°C"
                  f" ({src})")
        lines.append(f"**Day {i} – {day.date:%a %d %b}**{wx}")
        for a in day.activities:
            fee = f" · {_inr(a.fee_total)}" if a.fee_total else ""
            if a.kind is ActivityKind.ATTRACTION:
                lines.append(f"- {a.start:%H:%M}–{a.end:%H:%M} {a.name}{fee}")
            else:
                lines.append(f"- {a.start:%H:%M} {a.name}" + (f" ({a.note})" if a.note else ""))
        lines += [f"  - _{n}_" for n in day.notes]

    c = plan.costs
    lines += ["", "### Estimated cost",
              "| Item | Amount |", "|---|---:|",
              f"| Travel there | {_inr(c.outbound)} |"]
    if c.return_:
        lines.append(f"| Travel back | {_inr(c.return_)} |")
    lines += [f"| Hotel | {_inr(c.stay)} |",
              f"| Entry fees | {_inr(c.activities)} |",
              f"| Food & local transport (est.) | {_inr(c.daily_expenses)} |",
              f"| **Total** | **{_inr(c.total)}** |"]
    if c.budget is not None:
        word = "under" if (c.remaining or 0) >= 0 else "over"
        lines.append(f"| Budget | {_inr(c.budget)} ({_inr(abs(c.remaining or 0))} {word}) |")

    shown = [i for i in plan.issues if i.severity is not Severity.INFO or i.code.value in
             ("nights_adjusted", "early_arrival", "late_arrival", "off_season", "night_drive")]
    if shown:
        lines += ["", "### Things to know"]
        lines += [f"- {SEVERITY_ICON[i.severity]} {i.message}" for i in shown]
    if plan.tips:
        lines += ["", "### Local tips"]
        lines += [f"- {t.text} [{i}]" for i, t in enumerate(plan.tips, 1)]
        refs = " · ".join(f"[{i}] [{t.source.label}]({t.source.url})" for i, t in enumerate(plan.tips, 1))
        lines.append(f"<sub>{refs}. Travel guide text: Wikivoyage contributors, CC BY-SA 4.0.</sub>")
    if plan.notes:
        lines += ["", "<sub>Search notes: " + " ".join(n.rstrip(".") + "." for n in plan.notes)
                  + "</sub>"]
    if plan.recovery_actions:
        lines += ["", "### What I adjusted"]
        lines += [f"- {a}" for a in plan.recovery_actions]
    if plan.assumptions:
        lines += ["", "<sub>Assumptions: " + " ".join(plan.assumptions) + "</sub>"]
    return "\n".join(lines)


def render_question(q: PendingQuestion) -> str:
    lines = [q.text]
    if q.options:
        lines.append("")
        lines += [f"{i}. {o.label}" for i, o in enumerate(q.options, 1)]
        lines += ["", "Reply with a number, or tell me what you'd like instead."]
    return "\n".join(lines)


# ----------------------------------------------------------------- LLM summary

SUMMARY_SYSTEM = """You write the opening of a trip plan for a traveller in India.
You get the plan as JSON. Write 3-5 friendly sentences (under 110 words) covering: how they
travel, where they stay and why it suits them, and the highlight of the itinerary. Mention any
important warning in plain words. Use ONLY facts from the JSON. Do not list prices or times
other than the total cost, and do not judge how far under budget it is.
No headings, no bullet points; the detailed plan follows your text."""

_AMOUNT = re.compile(r"₹\s?([\d,]+)")
_TIME = re.compile(r"\b([01]?\d|2[0-3]):[0-5]\d\b")


def plan_facts(plan: TripPlan, places: PlaceDirectory) -> dict:
    r = plan.request
    return {
        "from": places.city(r.origin_city_id).name, "to": places.city(r.destination_city_id).name,
        "dates": [str(r.start_date), str(r.end_date)], "travellers": r.travellers.model_dump(),
        "style": r.preferences.style.value, "pace": r.preferences.pace.value,
        "interests": r.preferences.interests, "diet": r.preferences.diet.value,
        "outbound": plan.outbound.summary if plan.outbound else None,
        "return": plan.return_journey.summary if plan.return_journey else None,
        "hotel": ({"name": plan.stay.hotel.name, "stars": plan.stay.hotel.stars,
                   "area": plan.stay.hotel.area_name, "rating": plan.stay.hotel.rating,
                   "breakfast": plan.stay.room.breakfast_included} if plan.stay else None),
        "days": [{"date": str(d.date), "sights": [a.name for a in d.activities
                                                  if a.kind is ActivityKind.ATTRACTION],
                  "weather": d.weather.condition.value if d.weather else None}
                 for d in plan.days],
        "total_cost": plan.costs.total, "budget": plan.costs.budget,
        "warnings": [i.message for i in plan.issues if i.severity is Severity.WARNING],
        "adjustments": plan.recovery_actions,
    }


def is_grounded(summary: str, plan: TripPlan, rendered: str) -> bool:
    """Every ₹ amount and clock time in the summary must appear in the rendered plan."""
    allowed = {plan.costs.total, *(plan.costs.budget and [plan.costs.budget] or [])}
    allowed |= {int(m.replace(",", "")) for m in _AMOUNT.findall(rendered)}
    for m in _AMOUNT.findall(summary):
        if int(m.replace(",", "")) not in allowed:
            return False
    rendered_times = {m.group(0).zfill(5) for m in _TIME.finditer(rendered)}
    return all(m.group(0).zfill(5) in rendered_times for m in _TIME.finditer(summary))


@dataclass(frozen=True)
class Presentation:
    head: str              # "what changed", if this is a new version
    summary: str | None    # LLM opening, fact-checked against the rendered plan
    rendered: str          # the full deterministic plan (markdown)

    @property
    def full(self) -> str:
        return self.head + (f"{self.summary}\n\n" if self.summary else "") + self.rendered

    @property
    def brief(self) -> str:
        """For UIs that show the plan in their own panels: everything but the plan itself."""
        plan_line = "" if self.summary else "Your plan is ready: see the itinerary, map and budget."
        return (self.head + (self.summary or plan_line)).strip()


class Presenter:
    def __init__(self, llm: LLM, places: PlaceDirectory) -> None:
        self._llm = llm
        self._places = places

    async def present(self, plan: TripPlan, use_llm: bool = True, changes: list[str] | None = None,
                      previous_version: int | None = None) -> str:
        return (await self.present_parts(plan, use_llm, changes, previous_version)).full

    async def present_parts(self, plan: TripPlan, use_llm: bool = True,
                            changes: list[str] | None = None,
                            previous_version: int | None = None) -> "Presentation":
        rendered = render_plan(plan, self._places)
        head = ""
        if changes:
            head = (f"### What changed (v{previous_version} → v{plan.version})\n"
                    + "\n".join(f"- {c}" for c in changes) + "\n\n")
        elif previous_version is not None:
            head = "_Nothing in the plan needed to change._\n\n"
        summary = await self.summarise(plan, rendered) if use_llm and not changes else None
        return Presentation(head=head, summary=summary, rendered=rendered)

    async def summarise(self, plan: TripPlan, rendered: str) -> str | None:
        facts = json.dumps(plan_facts(plan, self._places), default=str, ensure_ascii=False)
        try:
            text = (await self._llm.text(SUMMARY_SYSTEM, [("user", facts)])).strip()
        except LLMError as e:
            log.info("summary unavailable: %s", e)
            return None
        if not text or len(text.split()) > 160:
            return None
        if not is_grounded(text, plan, rendered):
            log.warning("summary rejected by grounding check: %s", text)
            return None
        return text
