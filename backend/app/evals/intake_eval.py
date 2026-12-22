"""Intake: does a message become the right structured request?

Runs IntakeAgent.handle (the real prompt, the model's extraction, then the deterministic
merge: city resolution, date repair, per-person budgets, validation) on phrasing a traveller
would actually use: Hinglish, typos, relative dates, "me and my wife", "1.5 lakh", follow-ups
to a proposed plan, cancellations and yes/no answers. Scores each expected field separately.
"""

import datetime as dt
import time

from app.agents.conversation import ChoiceOption, PendingKind, PendingQuestion
from app.domain.trip import Travellers, TripRequest
from app.evals.harness import TODAY, Report, load_cases, rate, world
from app.llm.base import LLM, LLMError
from app.llm.usage import track

PLANNED = TripRequest(origin_city_id="lucknow", destination_city_id="goa", start_date=dt.date(2027, 1, 15),
                      end_date=dt.date(2027, 1, 18), travellers=Travellers(adults=2), budget_total=40_000)
PLAN_REPLY = ("Here's your plan: Lucknow → Goa, Fri 15 – Mon 18 Jan, 2 adults, ₹38,420 in total. "
              "Out: train 12321 (₹4,180); stay: 3★ Sea Breeze Inn, Calangute (₹14,400); back: "
              "IndiJet IJ214 (₹9,100). Approve it to book, or tell me what to change.")
CONTEXTS = {
    "planned": dict(request=PLANNED, has_plan=True, pending=None,
                    history=[("user", "4 days in Goa from Lucknow from 15 Jan, 2 adults, 40k"),
                             ("assistant", PLAN_REPLY)]),
    "booked": dict(request=PLANNED, has_plan=True, pending=None,
                   history=[("user", "book it"),
                            ("assistant", "Your trip is booked: train, hotel and return flight "
                                          "are confirmed.")]),
    "confirm_cancel": dict(request=PLANNED, has_plan=True, history=[("user", "cancel my trip")],
                           pending=PendingQuestion(kind=PendingKind.CHOICE, text="Cancel the whole trip? "
                                                   "You'd get ₹27,300 back.", options=[
                               ChoiceOption(label="Yes, cancel it", action="confirm_cancel"),
                               ChoiceOption(label="No, keep my booking", action="keep")])),
}


def _actual(res, key: str):
    r = res.request
    match key:
        case "status":
            return res.status.value
        case "origin" | "destination":
            return getattr(r, f"{key}_city_id")
        case "start_date" | "end_date":
            v = getattr(r, key)
            return v.isoformat() if v else None
        case "adults" | "children" | "seniors":
            return getattr(r.travellers, key)
        case "budget_total":
            return r.budget_total
        case "avoid_modes":
            return sorted(m.value for m in r.preferences.avoid_modes)
        case "diet" | "style":
            return getattr(r.preferences, key).value
        case "min_hotel_stars":
            return r.preferences.min_hotel_stars
        case "adjustments":
            return sorted(a.value for a in res.adjustments)
        case "cancel_parts":
            return sorted(res.cancel_parts)
        case "action":
            return res.action
    raise KeyError(key)


async def run(llm: LLM, mode: str) -> Report:
    report = Report("intake", mode)
    field_hits: list[bool] = []
    status_hits: list[bool] = []
    async with world(llm) as w:
        with track() as usage:
            for case in load_cases("intake"):
                ctx = CONTEXTS.get(case.get("context", ""), dict(request=TripRequest(), has_plan=False,
                                                                 pending=None, history=[]))
                row = dict(id=case["id"], problems=[])
                started = time.perf_counter()
                try:
                    res = await w.ctx.intake.handle(
                        user_text=case["text"], history=ctx["history"], request=ctx["request"],
                        travellers_confirmed=ctx["has_plan"], pending=ctx["pending"], today=TODAY,
                        has_plan=ctx["has_plan"])
                except LLMError as e:  # e.g. a replay miss: report it, don't stop the suite
                    row.update(ok=False, problems=[f"{type(e).__name__}: {e}"])
                    report.cases.append(row)
                    continue
                row["ms"] = int((time.perf_counter() - started) * 1000)
                for key, want in case["expect"].items():
                    got = _actual(res, key)
                    if key == "status" and isinstance(want, list):  # any of these is acceptable
                        hit = got in want
                    else:
                        want = sorted(want) if isinstance(want, list) else want
                        hit = got == want
                    (status_hits if key == "status" else field_hits).append(hit)
                    if not hit:
                        row["problems"].append(f"{key}: expected {want!r}, got {got!r}")
                row["ok"] = not row["problems"]
                report.cases.append(row)
        report.usage = usage.summary()
    report.add("cases fully correct", rate([c["ok"] for c in report.cases]), 0.85)
    report.add("intent / status accuracy", rate(status_hits), 0.9)
    report.add("field accuracy", rate(field_hits), 0.9)
    return report
