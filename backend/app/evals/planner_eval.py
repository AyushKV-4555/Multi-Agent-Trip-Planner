"""Planner quality, offline: a grid of trip requests through the full graph, no LLM.

Extraction is scripted (each case states every field), so this measures everything after the
language model: search, optimisation, replanning, itinerary and validation, over city pairs,
dates, group shapes, budgets, styles and constraints the unit tests don't enumerate.

Gated metrics (CI fails below the threshold):
  answered          every request ends in a valid plan or a question (never a crash or dead end),
                    and every question offers concrete options (raise budget, shorten, other date)
  invariants        presented plans are internally consistent (dates, costs add up, no overlaps)
  budget honesty    a plan over the budget always says so (OVER_BUDGET), never silently
  constraints       avoided transport modes never appear; minimum hotel stars respected or disclosed
"""

import datetime as dt
import json
import random
import time

from app.agents.intake import TripDetailsExtraction
from app.agents.replanner import RecoveryDecision
from app.data.generator.reference import load_reference
from app.domain.plan import ActivityKind, IssueCode, TripPlan
from app.evals.harness import TODAY, Report, percentile, rate, world
from app.llm.base import LLMError
from app.llm.fake import ScriptedLLM

# Popular origin cities, and destinations across every region and terrain.
ORIGINS = ["delhi", "mumbai", "bengaluru", "chennai", "kolkata", "hyderabad", "pune", "ahmedabad",
           "lucknow", "jaipur", "kochi", "chandigarh"]
DESTINATIONS = ["goa", "jaipur", "udaipur", "agra", "varanasi", "manali", "shimla", "rishikesh", "leh",
                "darjeeling", "gangtok", "munnar", "alleppey", "ooty", "coorg", "mysuru", "hampi",
                "puducherry", "port_blair", "amritsar", "jaisalmer", "srinagar", "kochi", "mumbai"]
GROUPS = [dict(adults=1), dict(adults=2), dict(adults=2, children=2), dict(adults=1, seniors=2)]
PER_PERSON_DAY = [None, 2_500, 6_000, 15_000]   # INR: none / tight / comfortable / generous
STYLES = ["budget", "comfort", "luxury"]


def grid(n: int = 40, seed: int = 7) -> list[dict]:
    rnd = random.Random(seed)
    cases = []
    while len(cases) < n:
        o, d = rnd.choice(ORIGINS), rnd.choice(DESTINATIONS)
        if o == d:
            continue
        start = TODAY + dt.timedelta(days=rnd.randint(7, 75))
        days = rnd.randint(2, 6)
        group = rnd.choice(GROUPS)
        people = sum(group.values())
        ppd = rnd.choice(PER_PERSON_DAY)
        case = dict(id=f"{len(cases):02d}-{o}-{d}", origin=o, destination=d, start_date=start.isoformat(),
                    end_date=(start + dt.timedelta(days=days - 1)).isoformat(), **group,
                    budget_total=ppd * people * days if ppd else None, style=rnd.choice(STYLES))
        roll = rnd.random()
        if roll < 0.2:
            case["avoid_modes"] = ["flight"]
        elif roll < 0.3:
            case["avoid_modes"] = ["bus"]
        if rnd.random() < 0.2:
            case["min_hotel_stars"] = 4
        cases.append(case)
    return cases


def plan_problems(plan: TripPlan) -> list[str]:
    """Invariants every presented plan must satisfy (mirrors tests/integration/helpers.py)."""
    out, r, c = [], plan.request, plan.costs
    if plan.outbound is None:
        out.append("no outbound journey")
    elif plan.return_journey and plan.return_journey.departure <= plan.outbound.arrival:
        out.append("return departs before arrival")
    if plan.stay:
        if plan.stay.check_out != r.end_date:
            out.append("check-out is not the return date")
        if plan.stay.check_in < r.start_date - dt.timedelta(days=1):
            out.append("check-in too early")
    if c.total != c.outbound + c.return_ + c.stay + c.activities + c.daily_expenses:
        out.append("costs don't add up")
    for day in plan.days:
        prev = None
        for a in day.activities:
            if a.end < a.start:
                out.append(f"activity ends before it starts on {day.date}")
            if a.kind is ActivityKind.ATTRACTION:
                if prev and a.start < prev:
                    out.append(f"overlapping sights on {day.date}")
                prev = a.end
    return out


def _names() -> dict[str, str]:
    return {c.id: c.name for c in load_reference().cities}


async def run(n: int = 40) -> Report:
    names = _names()
    report = Report("planner", "offline")
    latencies: list[float] = []
    async with world() as w:
        for case in grid(n):
            llm = ScriptedLLM()
            fields = {k: v for k, v in case.items() if k not in ("id", "origin", "destination")}
            llm.script(TripDetailsExtraction, TripDetailsExtraction(
                intent="plan_trip", origin=names[case["origin"]], destination=names[case["destination"]],
                **fields))
            llm.script(RecoveryDecision, LLMError("offline eval: the deterministic fallback order"))
            planner = w.planner(llm)
            started = time.perf_counter()
            row = dict(id=case["id"], problems=[])
            try:
                res = await planner.chat("plan it")
            except Exception as e:  # a crash is the worst outcome: record it and keep going
                row.update(outcome="crash", ok=False, problems=[f"{type(e).__name__}: {e}"])
                report.cases.append(row)
                continue
            latencies.append((time.perf_counter() - started) * 1000)
            plan = res.plan if res.pending is None else None
            row["outcome"] = ("plan" if plan and plan.is_valid else "ask" if res.pending
                              else "plan_with_errors" if plan else "dead_end")
            row["replans"] = sum(e.startswith("replan #") for e in res.events)
            if res.pending:
                row["options"] = len(res.pending.options)
                row["question"] = res.pending.text.splitlines()[0][:160]
                if not res.pending.options:
                    row["problems"].append("asked without offering options")
            if plan:
                row["invariants"] = plan_problems(plan)
                row["problems"] += row["invariants"]
                c, budget = plan.costs, case["budget_total"]
                row["total"] = c.total
                if budget:
                    row["within_budget"] = c.total <= budget
                    flagged = any(i.code is IssueCode.OVER_BUDGET for i in plan.issues)
                    row["budget_honest"] = c.total <= budget or flagged
                    if not row["budget_honest"]:
                        row["problems"].append(f"₹{c.total:,} over ₹{budget:,} without OVER_BUDGET")
                avoid = set(case.get("avoid_modes", []))
                modes = {leg.mode.value for j in (plan.outbound, plan.return_journey) if j for leg in j.legs}
                row["avoid_ok"] = not (avoid & modes)
                if not row["avoid_ok"]:
                    row["problems"].append(f"used avoided mode(s) {sorted(avoid & modes)}")
                if (stars := case.get("min_hotel_stars")) and plan.stay:
                    disclosed = bool(plan.recovery_actions) or any("star" in a.lower()
                                                                    for a in plan.assumptions)
                    row["stars_ok"] = plan.stay.hotel.stars >= stars or disclosed
                    if not row["stars_ok"]:
                        row["problems"].append(
                            f"{plan.stay.hotel.stars}★ hotel, asked ≥{stars}★, not disclosed")
                must = [a.id for a in w.ctx.attractions.for_city(case["destination"])
                        if a.must_see and not a.is_day_trip]
                seen = {a.attraction_id for d in plan.days for a in d.activities}
                row["must_see"] = len(seen & set(must)) / len(must) if must else 1.0
            row["ok"] = row["outcome"] in ("plan", "ask") and not row["problems"]
            report.cases.append(row)

    rows = report.cases
    planned = [r for r in rows if "total" in r]
    budgeted = [r for r in planned if "within_budget" in r]
    report.add("answered (valid plan or a clear question)",
               rate([r["outcome"] in ("plan", "ask") for r in rows]), 1.0)
    # A floor, not a target: the grid deliberately includes budgets below the cheapest workable
    # trip and routes that only exist by air with flights excluded; those must end in a question.
    report.add("valid plan rate", rate([r["outcome"] == "plan" for r in rows]), 0.55)
    report.add("questions offer concrete options",
               rate([r.get("options", 0) > 0 for r in rows if r["outcome"] == "ask"]), 1.0)
    report.add("plan invariants hold", rate([not r["invariants"] for r in planned]), 1.0)
    report.add("budget honesty (within, or flagged OVER_BUDGET)",
               rate([r["budget_honest"] for r in budgeted]), 1.0)
    report.add("within budget (of budgeted plans)", rate([r["within_budget"] for r in budgeted]))
    report.add("avoided modes respected", rate([r["avoid_ok"] for r in planned]), 1.0)
    report.add("min hotel stars respected or disclosed",
               rate([r["stars_ok"] for r in planned if "stars_ok" in r]), 1.0)
    report.add("must-see coverage (mean)", sum(r["must_see"] for r in planned) / max(len(planned), 1))
    report.add("latency p50", percentile(latencies, 50), fmt="ms")
    report.add("latency p95", percentile(latencies, 95), fmt="ms")
    outcomes: dict[str, int] = {}
    for r in rows:
        outcomes[r["outcome"]] = outcomes.get(r["outcome"], 0) + 1
    report.notes.append(f"{len(rows)} requests; outcomes {json.dumps(outcomes)}; "
                        f"{sum(r.get('replans', 0) for r in rows)} replans in total")
    return report
