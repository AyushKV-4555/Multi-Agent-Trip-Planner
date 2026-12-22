"""How booking results are shown to the traveller, and the follow-up questions they lead to.

Deterministic templates only: amounts, PNRs and refund rules must never be paraphrased by a model.
"""

from app.agents.conversation import ChoiceOption, PendingKind, PendingQuestion
from app.booking.disruptions import Assessment
from app.booking.service import tolerance
from app.domain.booking import BookingItem, BookingOutcome, BookingOutcomeKind, RefundQuote
from app.domain.plan import TripPlan

LABEL = {"outbound": "Outbound", "return": "Return", "stay": "Hotel"}


def _ticket(b: BookingItem) -> str:
    if b.kind == "hotel":
        return "confirmed"
    t = b.ticket_status or "CNF"
    if t.startswith("WL"):
        return f"**{t}** (waitlisted: confirms only if others cancel; refunded automatically if not)"
    if t.startswith("RAC"):
        return f"{t} (shared berth now; a full berth if others cancel)"
    return t


def render_items(items: list[BookingItem]) -> list[str]:
    lines = ["| | Booking | Reference | Status | Paid |", "|---|---|---|---|---:|"]
    for b in sorted(items, key=lambda b: b.starts_at):
        lines.append(f"| {LABEL[b.component]} | {b.description} | `{b.pnr}` | {_ticket(b)} "
                     f"| ₹{b.amount:,} |")
    return lines


def render_booking(trip_id: str, outcome: BookingOutcome, plan: TripPlan) -> str:
    o = outcome
    if o.kind is BookingOutcomeKind.CONFIRMED:
        lines = [f"🎉 **Booked!** Trip **{trip_id}**: ₹{o.charged:,} charged.", "", *render_items(o.items)]
        diff = o.charged - o.planned_total
        if diff:
            why = ("the new price you accepted" if diff > tolerance(o.planned_total)
                   else "within the small-change allowance")
            lines += ["", f"Prices moved by {'+' if diff > 0 else '−'}₹{abs(diff):,} since planning "
                          f"({why})."]
        local = plan.costs.total - o.planned_total  # taxis, food, fees: not bookable in advance
        if local > 0:
            lines += ["", f"Paid locally during the trip: about ₹{local:,} (airport/station taxis, "
                          "food, entry fees)."]
        lines += ["", "Say **cancel** any time to see what you'd get back."]
        return "\n".join(lines)
    if o.kind is BookingOutcomeKind.PRICE_CHANGED:
        rows = [f"- {LABEL[q.component]}: ₹{q.planned_price:,} → ₹{q.price:,}"
                for q in o.quotes if q.change]
        return "\n".join(["⚠️ Prices changed since I planned this. Nothing has been charged.", "",
                          *rows, "", f"New total for bookings: **₹{o.quoted_total:,}** "
                          f"(was ₹{o.planned_total:,}, +₹{o.quoted_total - o.planned_total:,})."])
    if o.kind is BookingOutcomeKind.UNAVAILABLE:
        return (f"⚠️ I couldn't book: {o.message}. Nothing has been charged and nothing is held.")
    undo = "; ".join(o.compensations) if o.compensations else "nothing had been booked yet"
    return (f"❌ Booking failed at **{o.failed_step}**: {o.message}.\n\n"
            f"I've rolled everything back: {undo}. You're not left with a partial booking.")


def booking_question(outcome: BookingOutcome) -> PendingQuestion | None:
    o = outcome
    if o.kind is BookingOutcomeKind.PRICE_CHANGED:
        rose = [q for q in o.quotes if q.change > 0]
        return PendingQuestion(kind=PendingKind.CHOICE, text="How would you like to proceed?", options=[
            ChoiceOption(label=f"Book at the new total of ₹{o.quoted_total:,}",
                         action=f"accept_price:{o.quoted_total}"),
            ChoiceOption(label="Look for alternatives to the " + " and ".join(
                LABEL[q.component].lower() for q in rose) + " instead",
                         action="replan:" + ",".join(q.component for q in rose)),
            ChoiceOption(label="Don't book for now", action="keep")])
    if o.kind is BookingOutcomeKind.UNAVAILABLE:
        gone = ",".join(q.component for q in o.quotes if not q.available)
        return PendingQuestion(kind=PendingKind.CHOICE, text="Shall I find a replacement?", options=[
            ChoiceOption(label="Yes, re-plan around it and show me", action=f"replan:{gone}"),
            ChoiceOption(label="Not now", action="keep")])
    if o.kind is BookingOutcomeKind.FAILED:
        return PendingQuestion(kind=PendingKind.CHOICE, text="What would you like to do?", options=[
            ChoiceOption(label="Try booking again", action="retry"),
            ChoiceOption(label="Not now", action="keep")])
    return None


def render_refund(q: RefundQuote, done: bool = False) -> str:
    if not q.lines:
        return "There are no active bookings to cancel."
    lines = ["| | Booking | Paid | Refund | Rule |", "|---|---|---:|---:|---|"]
    for x in q.lines:
        lines.append(f"| {LABEL[x.component]} | {x.description} | ₹{x.paid:,} | ₹{x.refund:,} | {x.rule} |")
    head = ("✅ Cancelled. Refund of" if done else "If you cancel now, you'd get back")
    tail = (" It goes back to your original payment method in 5–7 working days." if done else "")
    return "\n".join([f"{head} **₹{q.total_refund:,}** of ₹{q.total_paid:,}.{tail}", "", *lines])


def cancel_question(parts: list[str]) -> PendingQuestion:
    what = "the whole trip" if not parts else " and ".join(LABEL[p].lower() for p in parts)
    return PendingQuestion(kind=PendingKind.CHOICE, text=f"Cancel {what}?", options=[
        ChoiceOption(label="Yes, cancel", action="confirm_cancel"),
        ChoiceOption(label="No, keep my booking", action="keep")])


def render_assessment(a: Assessment, refund: int) -> str:
    lines = [f"🚨 {a.headline}"]
    if a.options or a.disruption.kind.value != "delayed":
        lines.append(f"You're entitled to a **full refund** of ₹{refund:,} for it.")
    lines += [f"- {w}" for w in a.warnings]
    return "\n".join(lines)


def disruption_question(a: Assessment) -> PendingQuestion:
    opts = [ChoiceOption(label=o.label, action=f"rebook:{i}") for i, o in enumerate(a.options)]
    opts += [ChoiceOption(label="Just refund it, I'll make my own arrangements", action="refund_only"),
             ChoiceOption(label="Cancel the whole trip", action="cancel_trip")]
    return PendingQuestion(kind=PendingKind.CHOICE, text="Here's what I can do:", options=opts)
