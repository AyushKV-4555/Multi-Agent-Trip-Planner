"""Supervisor: decide how to recover when the validator rejects a plan.

Design:
  * The *action space* is fixed and typed (RecoveryAction). Code decides which actions apply
    to the current issues and which have already been tried, so the loop always terminates.
  * The LLM picks one applicable action and says why, weighing the traveller's priorities
    (a luxury traveller may prefer a likely waitlist over a downgraded hotel). If the LLM
    fails or answers outside the allowed set, the first applicable action is used.
  * Anything the traveller would notice (other dates, more money, fewer nights) is never
    applied silently: it becomes a question with concrete, pre-checked options.
"""

import datetime as dt
import logging
import math
from enum import StrEnum

from pydantic import BaseModel, Field

from app.agents.conversation import ChoiceOption, PendingKind, PendingQuestion
from app.agents.stay import StayRelaxation
from app.agents.transport import TransportAgent, TransportRelaxation
from app.domain.plan import Issue, IssueCode, Severity, TripPlan
from app.domain.trip import TravelStyle, TripRequest
from app.llm.base import LLM, LLMError
from app.services.clock import Clock
from app.services.optimizer import OptimizationResult

log = logging.getLogger(__name__)


class RecoveryAction(StrEnum):
    NEARBY_GATEWAYS = "nearby_gateways"          # search more airports/stations further away
    ACCEPT_WAITLIST = "accept_waitlist"          # allow trains with a lower confirm chance
    DROP_AREA_PREFERENCE = "drop_area_preference"
    WIDEN_HOTEL_STARS = "widen_hotel_stars"      # one star lower than the style's range
    CHEAPEST_COMBINATION = "cheapest_combination"
    FEWER_PAID_ACTIVITIES = "fewer_paid_activities"
    ASK_USER = "ask_user"


# What each action invalidates, so only affected work re-runs.
ACTION_DIRTY = {
    RecoveryAction.NEARBY_GATEWAYS: {"outbound", "return"},
    RecoveryAction.ACCEPT_WAITLIST: {"outbound", "return"},
    RecoveryAction.DROP_AREA_PREFERENCE: {"stay"},
    RecoveryAction.WIDEN_HOTEL_STARS: {"stay"},
    RecoveryAction.CHEAPEST_COMBINATION: set(),
    RecoveryAction.FEWER_PAID_ACTIVITIES: set(),
}
ACTION_LABEL = {
    RecoveryAction.NEARBY_GATEWAYS: "searched airports and stations further from the city",
    RecoveryAction.ACCEPT_WAITLIST: "allowed train tickets that are likely (not certain) to confirm",
    RecoveryAction.DROP_AREA_PREFERENCE: "looked at hotels outside your preferred area",
    RecoveryAction.WIDEN_HOTEL_STARS: "included hotels one star lower",
    RecoveryAction.CHEAPEST_COMBINATION: "chose the cheapest workable combination",
    RecoveryAction.FEWER_PAID_ACTIVITIES: "favoured free sights over paid activities",
}


class Relaxations(BaseModel):
    transport: TransportRelaxation = Field(default_factory=TransportRelaxation)
    stay: StayRelaxation = Field(default_factory=StayRelaxation)
    cheapest: bool = False
    fewer_paid: bool = False
    applied: list[RecoveryAction] = Field(default_factory=list)


class RecoveryDecision(BaseModel):
    action: str = Field(description="Exactly one of the allowed action names")
    reason: str = Field(description="One sentence, addressed to the traveller")


class ReplanOutcome(BaseModel):
    action: RecoveryAction
    reason: str = ""
    relax: Relaxations
    dirty: set[str] = Field(default_factory=set)
    question: PendingQuestion | None = None


def applicable_actions(issues: list[Issue], relax: Relaxations, request: TripRequest
                       ) -> list[RecoveryAction]:
    """Fixes that address the current errors and haven't been tried, most sensible first.
    The order doubles as the fallback when the LLM is unavailable."""
    codes = {i.code for i in issues if i.severity is Severity.ERROR}
    tried = set(relax.applied)
    out: list[RecoveryAction] = []

    def offer(a: RecoveryAction, condition: bool = True) -> None:
        if condition and a not in tried and a not in out:
            out.append(a)

    if codes & {IssueCode.NO_OUTBOUND, IssueCode.NO_RETURN}:
        offer(RecoveryAction.NEARBY_GATEWAYS)
        offer(RecoveryAction.ACCEPT_WAITLIST)
    if IssueCode.NO_STAY in codes:
        offer(RecoveryAction.DROP_AREA_PREFERENCE, bool(request.preferences.hotel_area_tags))
        offer(RecoveryAction.WIDEN_HOTEL_STARS)
    if IssueCode.OVER_BUDGET in codes:
        offer(RecoveryAction.CHEAPEST_COMBINATION)
        offer(RecoveryAction.DROP_AREA_PREFERENCE, bool(request.preferences.hotel_area_tags))
        offer(RecoveryAction.WIDEN_HOTEL_STARS,
              request.preferences.style is not TravelStyle.LUXURY
              or request.preferences.min_hotel_stars is None)
        offer(RecoveryAction.FEWER_PAID_ACTIVITIES)
        offer(RecoveryAction.NEARBY_GATEWAYS)
    if IssueCode.ITINERARY_RULE in codes:
        offer(RecoveryAction.FEWER_PAID_ACTIVITIES)
    return out


def apply_action(action: RecoveryAction, relax: Relaxations) -> Relaxations:
    r = relax.model_copy(deep=True)
    match action:
        case RecoveryAction.NEARBY_GATEWAYS:
            r.transport.nearby_gateways = True
        case RecoveryAction.ACCEPT_WAITLIST:
            r.transport.min_confirm_probability = 0.5
        case RecoveryAction.DROP_AREA_PREFERENCE:
            r.stay.drop_area_preference = True
        case RecoveryAction.WIDEN_HOTEL_STARS:
            r.stay.stars_down += 1
        case RecoveryAction.CHEAPEST_COMBINATION:
            r.cheapest = True
        case RecoveryAction.FEWER_PAID_ACTIVITIES:
            r.fewer_paid = True
    r.applied.append(action)
    return r


SYSTEM = """You are the supervisor of a trip-planning team. The latest plan failed validation.
Choose ONE recovery action from the allowed list. Prefer actions that keep what the traveller
cares about most (their travel style, comfort, preferences) and change what they care least
about. Reply with the action name and a one-sentence reason addressed to the traveller."""


class Replanner:
    def __init__(self, llm: LLM, transport: TransportAgent, clock: Clock) -> None:
        self._llm = llm
        self._transport = transport
        self._clock = clock

    async def decide(self, plan: TripPlan, relax: Relaxations, attempts: int, max_attempts: int,
                     selection: OptimizationResult | None, locked: frozenset[str] = frozenset()
                     ) -> ReplanOutcome:
        """`locked`: components the traveller chose themselves; no fix may re-search them."""
        errors = plan.errors
        allowed = applicable_actions(errors, relax, plan.request) if attempts < max_attempts else []
        allowed = [a for a in allowed if not ACTION_DIRTY[a] & locked]
        if not allowed:
            question = await self.build_question(plan, selection)
            return ReplanOutcome(action=RecoveryAction.ASK_USER, relax=relax, question=question)

        action, reason = allowed[0], ""
        if len(allowed) > 1:
            action, reason = await self._choose(plan, errors, allowed)
        return ReplanOutcome(action=action, reason=reason or ACTION_LABEL[action],
                             relax=apply_action(action, relax), dirty=ACTION_DIRTY[action])

    async def _choose(self, plan: TripPlan, errors: list[Issue], allowed: list[RecoveryAction]
                      ) -> tuple[RecoveryAction, str]:
        p = plan.request.preferences
        prompt = (
            f"Traveller: style={p.style.value}, pace={p.pace.value}, "
            f"budget={plan.request.budget_total}, travellers={plan.request.travellers.total}, "
            f"preferred areas={p.hotel_area_tags or 'none'}, min stars={p.min_hotel_stars}.\n"
            f"Problems: {[e.message for e in errors]}\n"
            f"Allowed actions:\n" + "\n".join(f"- {a.value}: {ACTION_LABEL[a]}" for a in allowed))
        try:
            d = await self._llm.structured(RecoveryDecision, SYSTEM, [("user", prompt)], role="fast")
            action = RecoveryAction(d.action.strip().lower())
            if action in allowed:
                return action, d.reason
            log.info("supervisor chose disallowed action %s; using fallback", d.action)
        except (LLMError, ValueError) as e:
            log.info("supervisor LLM unavailable (%s); using fallback order", e)
        return allowed[0], ""

    # ------------------------------------------------------------- questions

    async def build_question(self, plan: TripPlan, selection: OptimizationResult | None
                             ) -> PendingQuestion | None:
        codes = {e.code for e in plan.errors}
        r = plan.request
        if IssueCode.NO_OUTBOUND in codes or IssueCode.NO_RETURN in codes:
            return await self._date_options(r, outbound=IssueCode.NO_OUTBOUND in codes)
        if IssueCode.OVER_BUDGET in codes:
            return self._budget_options(plan, selection)
        if IssueCode.NO_STAY in codes:
            return PendingQuestion(
                kind=PendingKind.CHOICE,
                text="I couldn't find a hotel that fits your group on these dates.",
                options=[ChoiceOption(label="Any hotel style is fine",
                                      patch={"preferences.min_hotel_stars": None,
                                             "preferences.hotel_area_tags": []})])
        return None

    async def _date_options(self, r: TripRequest, outbound: bool) -> PendingQuestion:
        avoid = [m.value for m in r.preferences.avoid_modes]
        relax = TransportRelaxation(nearby_gateways=True, min_confirm_probability=0.5)
        options: list[ChoiceOption] = []
        base = r.start_date if outbound else r.end_date
        for shift in (-1, 1, -2, 2):
            date = base + dt.timedelta(days=shift)
            if outbound and date <= self._clock.today():
                continue
            found = await self._transport.find(r, "outbound" if outbound else "return", date, relax)
            if not found.journeys:
                continue
            best = min(found.journeys, key=lambda j: j.total_cost)
            price = f"from ₹{best.total_cost:,}, {best.main_mode.value}"
            if outbound:
                patch = {"start_date": date.isoformat(),
                         "end_date": (r.end_date + dt.timedelta(days=shift)).isoformat()
                         if r.end_date else None}
                label = f"Leave on {date:%a %d %b} instead ({price})"
            else:
                if date <= r.start_date:
                    continue
                patch = {"end_date": date.isoformat()}
                label = f"Return on {date:%a %d %b} instead ({price})"
            options.append(ChoiceOption(label=label, patch=patch))
            if len(options) == 2:
                break
        if avoid:
            options.append(ChoiceOption(label=f"Allow {' / '.join(avoid)} after all",
                                        patch={"preferences.avoid_modes": []}))
        leg = "there" if outbound else "back"
        date = base
        text = f"I couldn't find any way {leg} on {date:%a %d %b}."
        if not options:
            text += " Nearby dates don't work either; could you suggest different dates?"
        return PendingQuestion(kind=PendingKind.CHOICE, text=text, options=options)

    @staticmethod
    def _budget_options(plan: TripPlan, selection: OptimizationResult | None) -> PendingQuestion:
        r = plan.request
        cheapest = plan.costs.total
        if selection and selection.cheapest:
            # The optimizer only estimated entry fees; use the itinerary's real figure.
            c = selection.cheapest.costs
            cheapest = min(cheapest, c.total - c.activities + plan.costs.activities)
        if r.budget_total is not None and cheapest <= r.budget_total:
            cheapest = plan.costs.total
        need = int(math.ceil(cheapest / 1000) * 1000)
        options = [ChoiceOption(label=f"Increase the budget to ₹{need:,}",
                                patch={"budget_total": need})]
        if r.nights and r.nights >= 2:
            options.append(ChoiceOption(label=f"Shorten the trip by one night (return "
                                              f"{r.end_date - dt.timedelta(days=1):%d %b})",
                                        patch={"end_date": (r.end_date - dt.timedelta(days=1)).isoformat()}))
        if r.preferences.style is not TravelStyle.BUDGET:
            options.append(ChoiceOption(label="Switch to a budget travel style",
                                        patch={"preferences.style": TravelStyle.BUDGET.value,
                                               "preferences.min_hotel_stars": None}))
        return PendingQuestion(
            kind=PendingKind.CHOICE,
            text=(f"The cheapest workable plan is about ₹{cheapest:,}, which is "
                  f"₹{cheapest - (r.budget_total or 0):,} over your ₹{r.budget_total:,} budget."),
            options=options)
