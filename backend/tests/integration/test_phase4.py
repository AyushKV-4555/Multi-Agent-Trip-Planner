"""Phase 4 scenarios: the booking saga and its compensations, price drift, idempotent retries,
cancellations with policy refunds, and disruptions (delay, cancellation, overbooking).

Failures are injected with FaultInjector rules, the same mechanism the CLI's --fault uses."""

import datetime as dt

import pytest
from sqlalchemy import select

from app.booking.service import tolerance
from app.db import models as m
from app.domain.booking import BookingOutcomeKind, BookingStatus, Disruption
from tests.integration.helpers import assert_plan_invariants, ex, planner_with, scripted

pytestmark = pytest.mark.integration

GOA = dict(origin="Lucknow", destination="Goa", start_date=dt.date(2027, 1, 15),
           end_date=dt.date(2027, 1, 18), adults=2, budget_total=90_000)


@pytest.fixture
def faults(base_ctx):
    """Fault rules for one test; the shared context is reset afterwards."""
    f = base_ctx.faults
    f.rules.clear()
    base_ctx.booking.supplier._gone.clear()
    yield f
    f.rules.clear()
    base_ctx.booking.supplier._gone.clear()


async def _planned(base_ctx, *more):
    """A presented Goa plan plus a planner scripted for the follow-up turns."""
    p = planner_with(base_ctx, scripted(ex(**GOA), *more))
    r = await p.chat("Goa from Lucknow 15-18 Jan, 2 adults, 90k")
    assert r.awaiting_approval and r.plan.is_valid
    return p, r


async def _rows(sessions, trip_id):
    async with sessions() as s:
        return list(await s.scalars(select(m.BookingRow).where(m.BookingRow.trip_id == trip_id)
                                    .order_by(m.BookingRow.id)))


async def _payments(base_ctx, trip_id):
    return await base_ctx.booking.repo.payment_for(trip_id)


# ---------------------------------------------------------------------- saga

async def test_saga_books_everything_and_charges_once(base_ctx, sessions, faults):
    _, r = await _planned(base_ctx)
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.CONFIRMED
    assert {b.component for b in out.items} == {"outbound", "return", "stay"}
    assert all(b.pnr and b.status is BookingStatus.CONFIRMED for b in out.items)
    [pay] = await _payments(base_ctx, r.trip_id)
    assert pay.amount == out.charged == sum(b.amount for b in out.items)

    types = [t for t, _ in await base_ctx.booking.repo.events(r.trip_id)]
    assert types.index("charged") > max(i for i, t in enumerate(types) if t == "held")
    assert types[-1] == "booking_completed"
    assert (await base_ctx.trips.by_thread(r.thread_id)).status == "booked"

    # A retry (e.g. the client timed out) books nothing new and charges nothing new.
    again = await base_ctx.booking.book(r.trip_id, r.plan)
    assert sorted(b.pnr for b in again.items) == sorted(b.pnr for b in out.items)
    assert len(await _payments(base_ctx, r.trip_id)) == 1
    assert len(await _rows(sessions, r.trip_id)) == 3


async def test_small_price_rise_is_absorbed(base_ctx, faults):
    _, r = await _planned(base_ctx)
    faults.rules["price:stay"] = "+1%"
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.CONFIRMED
    assert 0 < out.charged - out.planned_total <= tolerance(out.planned_total)


async def test_big_price_rise_needs_consent_and_nothing_is_held(base_ctx, sessions, faults):
    _, r = await _planned(base_ctx)
    faults.rules["price:outbound"] = "+15%"
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.PRICE_CHANGED and out.quoted_total > out.planned_total
    assert await _rows(sessions, r.trip_id) == [] and await _payments(base_ctx, r.trip_id) == []

    ok = await base_ctx.booking.book(r.trip_id, r.plan, accept_total=out.quoted_total)
    assert ok.kind is BookingOutcomeKind.CONFIRMED and ok.charged == out.quoted_total


async def test_sold_out_item_stops_before_any_side_effect(base_ctx, sessions, faults):
    _, r = await _planned(base_ctx)
    faults.rules["requote:stay"] = "sold_out"
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.UNAVAILABLE and "sold out" in out.message
    assert await _rows(sessions, r.trip_id) == []
    # Sold out stays sold out: retrying the same plan doesn't magically work.
    assert (await base_ctx.booking.book(r.trip_id, r.plan)).kind is BookingOutcomeKind.UNAVAILABLE


async def test_hold_failure_releases_earlier_holds(base_ctx, sessions, faults):
    _, r = await _planned(base_ctx)
    faults.rules["hold:return"] = "error"
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.FAILED and out.failed_step == "hold:return"
    status = {x.component: x.status for x in await _rows(sessions, r.trip_id)}
    assert status == {"outbound": "released", "return": "failed"}
    assert await _payments(base_ctx, r.trip_id) == []


async def test_declined_card_releases_all_holds(base_ctx, sessions, faults):
    _, r = await _planned(base_ctx)
    faults.rules["payment"] = "declined"
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.FAILED and out.failed_step == "payment"
    assert {x.status for x in await _rows(sessions, r.trip_id)} == {"released"}
    assert await _payments(base_ctx, r.trip_id) == []


async def test_confirm_failure_voids_refunds_and_a_retry_succeeds(base_ctx, sessions, faults):
    _, r = await _planned(base_ctx)
    faults.rules["confirm:stay"] = "error"
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    assert out.kind is BookingOutcomeKind.FAILED and out.failed_step == "confirm:stay"
    status = {x.component: x.status for x in await _rows(sessions, r.trip_id)}
    # Tickets already issued are voided; the hold that failed to confirm is given back.
    assert status == {"outbound": "cancelled", "return": "cancelled", "stay": "released"}
    failed = [d for t, d in await base_ctx.booking.repo.events(r.trip_id) if t == "booking_failed"]
    assert failed[-1]["step"] == "confirm:stay"
    [pay] = await _payments(base_ctx, r.trip_id)
    assert pay.refunded == pay.amount and pay.status == "refunded"
    assert any("refunded" in c for c in out.compensations)

    # The fault was transient: a new attempt is charged afresh (the refunded payment isn't reused).
    ok = await base_ctx.booking.book(r.trip_id, r.plan)
    assert ok.kind is BookingOutcomeKind.CONFIRMED
    pays = await _payments(base_ctx, r.trip_id)
    assert len(pays) == 2 and pays[1].amount == ok.charged and pays[1].refunded == 0


# -------------------------------------------------------------- cancellation

async def test_cancellation_refunds_follow_each_policy(base_ctx, faults):
    _, r = await _planned(base_ctx)
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    now = base_ctx.clock.now()
    expected = {b.component: b.policy.refund_for(b.amount, (b.starts_at - now).total_seconds() / 3600)
                for b in out.items}

    quote = await base_ctx.booking.refund_quote(r.trip_id)
    assert {x.component: x.refund for x in quote.lines} == expected

    done, failed = await base_ctx.booking.cancel(r.trip_id, {"stay"})
    assert not failed and [x.component for x in done.lines] == ["stay"]
    assert {b.component for b in await base_ctx.booking.repo.active(r.trip_id)} == {"outbound", "return"}

    done2, _ = await base_ctx.booking.cancel(r.trip_id)
    assert (await base_ctx.trips.by_thread(r.thread_id)).status == "cancelled"
    [pay] = await _payments(base_ctx, r.trip_id)
    assert pay.refunded == sum(expected.values()) == done.total_refund + done2.total_refund


async def test_supplier_cancelled_item_is_refunded_in_full(base_ctx, faults):
    _, r = await _planned(base_ctx)
    out = await base_ctx.booking.book(r.trip_id, r.plan)
    paid = next(b.amount for b in out.items if b.component == "outbound")
    q = await base_ctx.booking.refund_quote(r.trip_id, {"outbound"}, involuntary={"outbound"})
    assert q.total_refund == paid


# ------------------------------------------------------------ conversations

async def test_approve_books_and_changes_are_refused_afterwards(base_ctx, faults):
    p, r = await _planned(base_ctx, ex(intent="approve"), ex(budget_total=70_000))
    r2 = await p.chat("book it", r.thread_id)
    assert r2.status == "booked" and len(r2.bookings) == 3
    assert "Booked" in r2.reply and all(b.pnr in r2.reply for b in r2.bookings)

    r3 = await p.chat("actually make the budget 70k", r.thread_id)
    assert "booked" in r3.reply.lower() and r3.plan.version == r.plan.version
    assert r3.plan.request.budget_total == 90_000


async def test_price_rise_in_conversation_then_accept(base_ctx, faults):
    p, r = await _planned(base_ctx, ex(intent="approve"), ex(selected_option=1))
    faults.rules["price:stay"] = "+20%"
    r2 = await p.chat("approve", r.thread_id)
    assert r2.status == "approved" and r2.pending and "Prices changed" in r2.reply
    assert r2.pending.options[0].action.startswith("accept_price:")
    r3 = await p.chat("yes, book at the new price", r.thread_id)
    assert r3.status == "booked" and not r3.pending


async def test_declined_card_then_retry_in_conversation(base_ctx, faults):
    p, r = await _planned(base_ctx, ex(intent="approve"), ex(intent="approve"))
    faults.rules["payment"] = "declined"
    r2 = await p.chat("approve", r.thread_id)
    assert "rolled everything back" in r2.reply and r2.pending.options[0].action == "retry"
    r3 = await p.chat("go ahead, try again", r.thread_id)  # approve to an action question = option 1
    assert r3.status == "booked"


async def test_sold_out_hotel_replanned_then_booked(base_ctx, faults):
    p, r = await _planned(base_ctx, ex(intent="approve"), ex(selected_option=1), ex(intent="approve"))
    faults.rules["requote:stay"] = "sold_out"
    r2 = await p.chat("approve", r.thread_id)
    assert r2.pending.options[0].action == "replan:stay"
    r3 = await p.chat("1", r.thread_id)
    assert r3.awaiting_approval and r3.plan.version == r.plan.version + 1
    assert r3.plan.stay.hotel.id != r.plan.stay.hotel.id
    assert r3.plan.outbound.id == r.plan.outbound.id, "only the hotel was re-planned"
    assert_plan_invariants(r3.plan)
    r4 = await p.chat("approve", r.thread_id)
    assert r4.status == "booked"


async def test_cancel_in_conversation_asks_first(base_ctx, faults):
    p, r = await _planned(base_ctx, ex(intent="approve"), ex(intent="cancel"), ex(selected_option=2),
                          ex(intent="cancel"), ex(selected_option=1))
    await p.chat("approve", r.thread_id)
    r2 = await p.chat("cancel my trip", r.thread_id)
    assert "you'd get back" in r2.reply and [o.action for o in r2.pending.options] == [
        "confirm_cancel", "keep"]
    r3 = await p.chat("no, keep it", r.thread_id)
    assert r3.status == "booked" and len(r3.bookings) == 3
    await p.chat("cancel everything", r.thread_id)
    r5 = await p.chat("yes", r.thread_id)
    assert r5.status == "cancelled" and "Cancelled" in r5.reply and not r5.bookings


async def test_cancel_before_booking_is_explained(base_ctx, faults):
    p, r = await _planned(base_ctx, ex(intent="cancel"))
    r2 = await p.chat("cancel", r.thread_id)
    assert "nothing to cancel" in r2.reply.lower()


# --------------------------------------------------------------- disruptions

async def _booked(base_ctx, *more):
    p, r = await _planned(base_ctx, ex(intent="approve"), *more)
    r2 = await p.chat("approve", r.thread_id)
    assert r2.status == "booked"
    return p, r2


async def test_delay_shifts_the_itinerary_without_asking(base_ctx, faults):
    p, r = await _booked(base_ctx)
    res = await p.notify(r.thread_id, Disruption(kind="delayed", component="outbound",
                                                 delay_minutes=180))
    assert "delayed by 3h 00m" in res.reply and not res.pending
    assert "same booking, new times" in res.reply
    assert res.plan.version == r.plan.version + 1
    assert res.plan.outbound.arrival == r.plan.outbound.arrival + dt.timedelta(minutes=180)
    assert res.plan.days[0].activities != r.plan.days[0].activities or not r.plan.days[0].activities
    assert res.status == "booked" and len(res.bookings) == 3


async def test_cancelled_flight_is_rebooked_with_full_refund(base_ctx, sessions, faults):
    p, r = await _booked(base_ctx, ex(selected_option=1))
    old = next(b for b in r.bookings if b.component == "outbound")
    res = await p.notify(r.thread_id, Disruption(kind="cancelled", component="outbound"))
    assert "full refund" in res.reply and res.pending
    actions = [o.action for o in res.pending.options]
    assert actions[0] == "rebook:0" and actions[-2:] == ["refund_only", "cancel_trip"]

    r2 = await p.chat("1", r.thread_id)
    assert "Rebooked" in r2.reply and r2.plan.version == r.plan.version + 1
    assert r2.plan.outbound.id != r.plan.outbound.id
    new = next(b for b in r2.bookings if b.component == "outbound")
    assert new.pnr != old.pnr and len(r2.bookings) == 3
    rows = {x.idempotency_key: x for x in await _rows(sessions, r.trip_id)}
    old_row = next(x for x in rows.values() if x.pnr == old.pnr)
    assert old_row.status == "cancelled" and old_row.refunded == old.amount
    # The refund goes back against the payment that bought the cancelled ticket.
    first, second = await _payments(base_ctx, r.trip_id)
    assert first.id == old.payment_id and first.refunded == old.amount and second.refunded == 0


async def test_cancelled_flight_refund_only(base_ctx, faults):
    p, r = await _booked(base_ctx)
    res = await p.notify(r.thread_id, Disruption(kind="cancelled", component="return"))
    n = len(res.pending.options)  # "refund only" is the second-last option
    queue = p.ctx.llm._structured["TripDetailsExtraction"]
    queue.clear()
    queue.append(ex(selected_option=n - 1))
    r2 = await p.chat("just refund it", r.thread_id)
    assert {b.component for b in r2.bookings} == {"outbound", "stay"} and r2.status == "booked"


async def test_overbooked_hotel_offers_comparable_hotels(base_ctx, faults):
    p, r = await _booked(base_ctx)
    res = await p.notify(r.thread_id, Disruption(kind="hotel_overbooked", component="stay"))
    a = (await p.graph.aget_state({"configurable": {"thread_id": r.thread_id}})).values["disruption"]
    assert a.options and all(o.stay.hotel.stars >= r.plan.stay.hotel.stars for o in a.options)
    assert all(o.stay.hotel.id != r.plan.stay.hotel.id for o in a.options)
    assert "overbooked" in res.reply


async def test_disruption_without_booking_is_ignored(base_ctx, faults):
    p, r = await _planned(base_ctx)
    res = await p.notify(r.thread_id, Disruption(kind="cancelled", component="outbound"))
    assert "no booked trip" in res.reply.lower()
