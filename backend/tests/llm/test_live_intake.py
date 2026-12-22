"""Live checks against the real LLM (opt-in: RUN_LLM_TESTS=1). They guard the assumptions the
scripted scenario tests make about extraction: phrasing in, structured fields out."""

import datetime as dt
import os

import pytest

from app.agents.intake import SYSTEM_PROMPT, Intent, TripDetailsExtraction, repair_year
from app.config import get_settings

pytestmark = [pytest.mark.llm,
              pytest.mark.skipif(os.getenv("RUN_LLM_TESTS") != "1", reason="set RUN_LLM_TESTS=1")]

TODAY = dt.date(2026, 12, 22)


async def _extract(text: str) -> TripDetailsExtraction:
    from app.llm.groq import GroqLLM
    system = SYSTEM_PROMPT.format(today=TODAY.isoformat(), weekday=TODAY.strftime("%A"),
                                  known="nothing yet", pending="none", has_plan="no")
    return await GroqLLM(get_settings()).structured(TripDetailsExtraction, system, [("user", text)])


async def test_full_request():
    ex = await _extract("4 days in Goa from Lucknow from 15 Jan, 2 adults and a kid, 40k, veg")
    assert ex.intent is Intent.PLAN_TRIP
    assert ex.destination.lower() == "goa" and ex.origin.lower() == "lucknow"
    assert repair_year(ex.start_date, "from 15 Jan", TODAY) == dt.date(2027, 1, 15)
    assert (ex.duration_days == 4) or ex.end_date == dt.date(2027, 1, 18)
    assert ex.adults == 2 and ex.children == 1
    assert ex.budget_total == 40_000
    assert ex.diet and ex.diet.value == "vegetarian"


async def test_preferences_and_budget_per_person():
    ex = await _extract("Manali trip, no flights please, 15k per person, we like adventure")
    assert "flight" in [m.value for m in ex.avoid_modes]
    assert ex.budget_per_person == 15_000
    assert any("advent" in i.lower() for i in ex.interests)


async def test_option_selection_and_greeting():
    ex = await _extract("let's go with option 2")
    assert ex.selected_option == 2
    ex = await _extract("hello there!")
    assert ex.intent is Intent.GREETING


async def test_question_approve_and_adjustment_intents():
    from app.agents.intake import Adjustment
    system = SYSTEM_PROMPT.format(today=TODAY.isoformat(), weekday=TODAY.strftime("%A"),
                                  known='{"destination_city_id": "goa"}', pending="", has_plan="yes")
    from app.llm.groq import GroqLLM
    llm = GroqLLM(get_settings())

    async def run(text):
        return await llm.structured(TripDetailsExtraction, system, [("user", text)])

    assert (await run("is it safe to swim at the beaches there?")).intent is Intent.QUESTION
    assert (await run("looks great, go ahead and approve")).intent is Intent.APPROVE
    ex = await run("can you find a cheaper hotel?")
    assert ex.intent is Intent.PLAN_TRIP and Adjustment.CHEAPER_HOTEL in ex.adjustments


async def test_cancel_intent_and_yes_no_answers():
    from app.agents.conversation import ChoiceOption, PendingKind, PendingQuestion
    from app.agents.intake import CancelPart, _pending_text
    from app.llm.groq import GroqLLM
    llm = GroqLLM(get_settings())
    known = '{"destination_city_id": "goa"}'

    async def run(text, pending=None):
        system = SYSTEM_PROMPT.format(today=TODAY.isoformat(), weekday=TODAY.strftime("%A"),
                                      known=known, pending=_pending_text(pending), has_plan="yes")
        return await llm.structured(TripDetailsExtraction, system, [("user", text)])

    ex = await run("please cancel the hotel booking")
    assert ex.intent is Intent.CANCEL and ex.cancel_parts == [CancelPart.STAY]
    ex = await run("cancel my whole trip")
    assert ex.intent is Intent.CANCEL and set(ex.cancel_parts) in (set(), set(CancelPart))

    confirm = PendingQuestion(kind=PendingKind.CHOICE, text="Cancel the whole trip?", options=[
        ChoiceOption(label="Yes, cancel", action="confirm_cancel"),
        ChoiceOption(label="No, keep my booking", action="keep")])
    assert (await run("yes", confirm)).selected_option == 1
    assert (await run("no, keep it", confirm)).selected_option == 2
