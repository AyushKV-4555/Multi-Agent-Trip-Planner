"""End-to-end conversations: real model (recorded), real graph, real providers and booking.

Each scenario is a short conversation with a check after every turn. A scenario passes only
if every turn does, so this catches what per-component evals can't: a follow-up that loses
context, an approval that doesn't book, a cancellation that cancels the wrong thing.
"""

import time
from collections.abc import Callable
from dataclasses import dataclass

from app.agents.advisor import Advisor
from app.domain.common import TransportMode
from app.evals.harness import RECORDINGS, Report, SnapshotKB, rate, world
from app.graph.planner import TurnResult
from app.llm.base import LLM
from app.llm.usage import track

Check = Callable[[TurnResult, list[TurnResult]], str | None]  # returns a problem, or None


def plan_ready(r: TurnResult, _) -> str | None:
    if r.pending or not r.plan or not r.plan.is_valid:
        return f"expected a valid plan, got: {r.reply[:140]!r}"
    if not r.awaiting_approval:
        return "plan not offered for approval"
    return None


def asks(*words: str) -> Check:
    def check(r: TurnResult, _) -> str | None:
        if r.plan is not None and not r.pending and r.awaiting_approval:
            return "planned instead of asking"
        if not any(w.lower() in r.reply.lower() for w in words):
            return f"expected a question about {words}, got: {r.reply[:140]!r}"
        return None
    return check


def all_of(*checks: Check) -> Check:
    def check(r, hist):
        return next((p for c in checks if (p := c(r, hist))), None)
    return check


def field(get: Callable[[TurnResult], object], want: object, what: str) -> Check:
    def check(r, _):
        got = get(r) if r.plan else None
        return None if got == want else f"{what}: expected {want!r}, got {got!r}"
    return check


def no_mode(mode: TransportMode) -> Check:
    def check(r, _):
        p = r.plan
        modes = {leg.mode for j in (p.outbound, p.return_journey) if j for leg in j.legs} if p else set()
        return f"plan uses {mode.value}" if mode in modes else None
    return check


def cheaper_stay(r: TurnResult, hist: list[TurnResult]) -> str | None:
    before = hist[-1].plan
    if not (r.plan and before and r.plan.stay and before.stay):
        return "no stay to compare"
    if r.plan.stay.total_cost >= before.stay.total_cost:
        return f"stay not cheaper: ₹{r.plan.stay.total_cost:,} vs ₹{before.stay.total_cost:,}"
    return None


def status(want: str, active: int | None = None) -> Check:
    def check(r, _):
        if r.status != want:
            return f"status {r.status!r}, expected {want!r}: {r.reply[:140]!r}"
        if active is not None and len(r.bookings) != active:
            return f"{len(r.bookings)} active bookings, expected {active}"
        return None
    return check


def plan_unchanged(r: TurnResult, hist: list[TurnResult]) -> str | None:
    before = hist[-1].plan
    return None if r.plan and before and r.plan.version == before.version else "the plan changed"


def says(*words: str) -> Check:
    def check(r, _):
        missing = [w for w in words if w.lower() not in r.reply.lower()]
        return f"reply lacks {missing}: {r.reply[:140]!r}" if missing else None
    return check


def offers_actions(*actions: str) -> Check:
    def check(r, _):
        got = [o.action for o in r.pending.options] if r.pending else []
        return None if got[:len(actions)] == list(actions) else f"options {got}, expected {list(actions)}"
    return check


@dataclass
class Scenario:
    id: str
    turns: list[tuple[str, Check]]


SCENARIOS = [
    Scenario("plan-change-approve-book", [
        ("Plan 4 days in Jaipur from Delhi from 15 Jan for 2 adults, budget 60k",
         all_of(plan_ready, field(lambda r: r.plan.request.destination_city_id, "jaipur", "destination"),
                field(lambda r: r.plan.request.travellers.adults, 2, "adults"))),
        ("can you find a cheaper hotel?", all_of(plan_ready, cheaper_stay)),
        ("looks good, book it", status("booked", 3)),
    ]),
    Scenario("missing-details-dialogue", [
        ("I want to go to Goa", asks("from", "where")),
        ("from Pune, 10 to 14 Jan", asks("how many", "people", "travell")),
        ("me and my wife", all_of(plan_ready, field(lambda r: r.plan.request.travellers.adults, 2, "adults"),
                                  field(lambda r: r.plan.request.origin_city_id, "pune", "origin"))),
    ]),
    Scenario("constraint-then-question", [
        ("Mumbai to Goa 20 to 23 Jan, solo trip, no flights please",
         all_of(plan_ready, no_mode(TransportMode.FLIGHT))),
        ("is it safe to swim at the beaches there?", plan_unchanged),
    ]),
    Scenario("book-then-cancel-hotel", [
        ("Bengaluru to Mysuru 8 to 10 Jan for 2 adults", plan_ready),
        ("approve", status("booked", 3)),
        ("please cancel just the hotel", all_of(says("back"), offers_actions("confirm_cancel", "keep"))),
        ("yes", all_of(status("booked", 2), lambda r, _: "stay still active"
                       if any(b.component == "stay" for b in r.bookings) else None)),
    ]),
    Scenario("greeting-and-off-topic", [
        ("hi there", says("trip")),
        ("who won the cricket world cup in 2011?", says("only help")),
    ]),
]


async def run(llm: LLM, mode: str) -> Report:
    report = Report("e2e", mode)
    turn_hits: list[bool] = []
    latencies: list[int] = []
    async with world(llm) as w:
        kb = SnapshotKB(w.ctx.kb, RECORDINGS / "e2e_passages.json", mode)
        w.ctx.kb, w.ctx.advisor = kb, Advisor(llm, kb)
        with track() as usage:
            for sc in SCENARIOS:
                planner = w.planner()
                hist: list[TurnResult] = []
                row = dict(id=sc.id, problems=[], turns=0)
                thread = None
                for i, (text, check) in enumerate(sc.turns, 1):
                    started = time.perf_counter()
                    try:
                        r = await planner.chat(text, thread)
                    except Exception as e:
                        row["problems"].append(f"turn {i} crashed: {type(e).__name__}: {e}")
                        turn_hits.append(False)
                        break
                    latencies.append(int((time.perf_counter() - started) * 1000))
                    thread = r.thread_id
                    problem = check(r, hist)
                    turn_hits.append(problem is None)
                    row["turns"] = i
                    if problem:
                        row["problems"].append(f"turn {i} ({text!r}): {problem}")
                        break  # later turns depend on this one
                    hist.append(r)
                row["ok"] = not row["problems"]
                report.cases.append(row)
        report.usage = usage.summary()
    report.add("scenarios passing end to end", rate([c["ok"] for c in report.cases]), 0.8)
    report.add("turns passing", rate(turn_hits), 0.9)
    report.add("turn latency p50 (in replay: without model time)", sorted(latencies)[len(latencies) // 2]
               if latencies else 0, fmt="ms")
    return report
