"""Booking saga, cancellations with refunds, and single-item rebooking.

Booking a trip touches several independent suppliers plus a payment provider, with no shared
transaction. A saga orders the steps so that every failure has a compensating action:

    1. re-price everything          (no side effects: stop here on sold-out or a big price jump)
    2. hold each item               (failure -> release earlier holds)
    3. charge the payment once      (failure -> release all holds)
    4. confirm each hold            (failure -> void confirmed tickets, release the rest,
                                     refund the payment)

Intent is recorded before each supplier call (bookings.status=pending) and every step and
compensation is appended to booking_events, so a crashed run can be reconciled. Idempotency
keys (trip:version:component, trip:version for payment) make a retry safe: nothing is booked
or charged twice.
"""

import datetime as dt
import logging
from dataclasses import dataclass

from app.booking.gateway import PaymentDeclined, PaymentGateway, SupplierError, SupplierGateway
from app.booking.repository import BookingRepository
from app.domain.booking import (
    BookingItem,
    BookingOutcome,
    BookingOutcomeKind,
    BookingStatus,
    Component,
    Quote,
    RefundLine,
    RefundQuote,
)
from app.domain.plan import BookingRef, Journey, StayChoice, TripPlan
from app.domain.trip import TripRequest
from app.services.clock import Clock

log = logging.getLogger(__name__)

PRICE_TOLERANCE_ABS = 500      # absorb small increases silently...
PRICE_TOLERANCE_PCT = 0.02     # ...up to the larger of ₹500 or 2% of the bookable total


@dataclass(frozen=True)
class Bookable:
    component: Component
    kind: str
    supplier_ref: str
    description: str
    starts_at: dt.datetime
    ref: BookingRef | None = None
    stay: StayChoice | None = None


def bookables(plan: TripPlan) -> list[Bookable]:
    out: list[Bookable] = []
    for comp, j in (("outbound", plan.outbound), ("return", plan.return_journey)):
        if j is not None and j.booking_ref is not None:
            out.append(journey_bookable(comp, j))
    if plan.stay:
        out.append(stay_bookable(plan.stay))
    return out


def journey_bookable(component: Component, j: Journey) -> Bookable:
    ref = j.booking_ref
    return Bookable(component=component, kind=ref.kind, supplier_ref=ref.offer_id,
                    description=f"{j.summary} ({ref.option})", starts_at=ref.starts_at, ref=ref)


def stay_bookable(s: StayChoice) -> Bookable:
    start = dt.datetime.combine(s.check_in, s.hotel.check_in_time,
                                tzinfo=dt.timezone(dt.timedelta(hours=5, minutes=30)))
    return Bookable(component="stay", kind="hotel", supplier_ref=s.offer_id,
                    description=f"{s.hotel.name}, {s.rooms} × {s.room.room_name}, "
                                f"{s.check_in:%d %b}–{s.check_out:%d %b}", starts_at=start, stay=s)


def tolerance(planned_total: int) -> int:
    return max(PRICE_TOLERANCE_ABS, int(planned_total * PRICE_TOLERANCE_PCT))


class BookingService:
    def __init__(self, supplier: SupplierGateway, payments: PaymentGateway,
                 repo: BookingRepository, clock: Clock) -> None:
        self.supplier = supplier
        self.payments = payments
        self.repo = repo
        self.clock = clock

    # ------------------------------------------------------------------ quotes

    async def requote(self, items: list[Bookable], request: TripRequest) -> list[Quote]:
        out = []
        for b in items:
            if b.ref is not None:
                out.append(await self.supplier.requote_journey(b.component, b.ref))
            else:
                out.append(await self.supplier.requote_stay(b.stay, request))
        return out

    # -------------------------------------------------------------------- saga

    async def book(self, trip_id: str, plan: TripPlan, accept_total: int | None = None) -> BookingOutcome:
        items = bookables(plan)
        key = f"{trip_id}:v{plan.version}"
        # A run that crashed mid-way retries with the same key (nothing is charged twice); a run
        # that failed and was compensated starts a fresh attempt, so its refunded payment isn't reused.
        attempt = await self.repo.count_events(trip_id, "booking_failed", version=plan.version)
        pay_key = key if attempt == 0 else f"{key}:a{attempt + 1}"
        await self.repo.log(trip_id, "booking_started", version=plan.version)

        quotes = await self.requote(items, plan.request)
        planned = sum(q.planned_price for q in quotes)
        quoted = sum(q.price for q in quotes)
        base = dict(quotes=quotes, planned_total=planned, quoted_total=quoted)
        missing = [q for q in quotes if not q.available]
        if missing:
            msg = "; ".join(f"{q.component}: {q.reason}" for q in missing)
            await self.repo.log(trip_id, "booking_unavailable", detail=msg)
            return BookingOutcome(kind=BookingOutcomeKind.UNAVAILABLE, message=msg, **base)
        if quoted - planned > tolerance(planned) and (accept_total is None or quoted > accept_total):
            await self.repo.log(trip_id, "price_changed", planned=planned, quoted=quoted)
            return BookingOutcome(kind=BookingOutcomeKind.PRICE_CHANGED, **base,
                                  message=f"Prices went up by ₹{quoted - planned:,} since planning.")

        # 2. hold
        rows: list[BookingItem] = []
        for b, q in zip(items, quotes, strict=True):
            row = await self.repo.upsert(trip_id, plan.version, BookingItem(
                component=b.component, kind=b.kind, supplier_ref=b.supplier_ref,
                description=b.description, amount=q.price, status=BookingStatus.PENDING,
                ticket_status=q.status, starts_at=b.starts_at, policy=q.policy), f"{key}:{b.component}")
            if row.status is BookingStatus.CONFIRMED:  # done by an earlier, interrupted run
                rows.append(row)
                continue
            try:
                hold_id = await self.supplier.hold(b.component, b.supplier_ref, q.price)
            except SupplierError as e:
                await self.repo.update(row.id, status=BookingStatus.FAILED)
                comp = await self._release(trip_id, rows)
                return await self._failed(trip_id, plan.version, f"hold:{b.component}", str(e),
                                          comp, base)
            await self.repo.update(row.id, status=BookingStatus.HELD, hold_id=hold_id)
            rows.append(row.model_copy(update={"status": BookingStatus.HELD, "hold_id": hold_id}))
            await self.repo.log(trip_id, "held", component=b.component, hold_id=hold_id, amount=q.price)

        # 3. pay once for everything
        try:
            payment_id = await self.payments.charge(trip_id, quoted, pay_key)
        except PaymentDeclined as e:
            comp = await self._release(trip_id, rows)
            return await self._failed(trip_id, plan.version, "payment", str(e), comp, base)
        await self.repo.log(trip_id, "charged", payment_id=payment_id, amount=quoted)

        # 4. confirm
        confirmed: list[BookingItem] = []
        for row in rows:
            if row.status is BookingStatus.CONFIRMED:
                confirmed.append(row)
                continue
            try:
                pnr, ticket = await self.supplier.confirm(row.component, row.hold_id, row.kind,
                                                          row.ticket_status)
            except SupplierError as e:
                await self.repo.update(row.id, status=BookingStatus.FAILED)
                done = {c.id for c in confirmed}
                comp = await self._void(trip_id, confirmed)
                comp += await self._release(trip_id, [r for r in rows if r.id not in done])
                refunded = await self._refund_payment(trip_id, payment_id, quoted)
                comp.append(f"refunded ₹{refunded:,} to your card")
                return await self._failed(trip_id, plan.version, f"confirm:{row.component}", str(e),
                                          comp, base)
            await self.repo.update(row.id, status=BookingStatus.CONFIRMED, pnr=pnr, ticket_status=ticket,
                                   payment_id=payment_id)
            confirmed.append(row.model_copy(update={"status": BookingStatus.CONFIRMED, "pnr": pnr,
                                                    "ticket_status": ticket, "payment_id": payment_id}))
            await self.repo.log(trip_id, "confirmed", component=row.component, pnr=pnr)

        await self.repo.set_trip_status(trip_id, "booked")
        await self.repo.log(trip_id, "booking_completed", total=quoted)
        return BookingOutcome(kind=BookingOutcomeKind.CONFIRMED, items=confirmed, charged=quoted, **base)

    async def _release(self, trip_id: str, rows: list[BookingItem]) -> list[str]:
        done = []
        for r in rows:
            if r.status is BookingStatus.HELD and r.hold_id:
                await self.supplier.release(r.hold_id)
                await self.repo.update(r.id, status=BookingStatus.RELEASED)
                await self.repo.log(trip_id, "compensation_release", component=r.component)
                done.append(f"released the {r.component} hold")
        return done

    async def _void(self, trip_id: str, rows: list[BookingItem]) -> list[str]:
        """Cancel tickets confirmed moments ago. Within the void window there's no fee."""
        done = []
        for r in rows:
            try:
                await self.supplier.cancel(r.pnr)
            except SupplierError:
                await self.repo.log(trip_id, "compensation_failed", component=r.component, pnr=r.pnr)
                done.append(f"could not void {r.component} ({r.pnr}); flagged for manual follow-up")
                continue
            await self.repo.update(r.id, status=BookingStatus.CANCELLED, refunded=r.amount)
            await self.repo.log(trip_id, "compensation_void", component=r.component, pnr=r.pnr)
            done.append(f"voided the {r.component} booking {r.pnr}")
        return done

    async def _refund_payment(self, trip_id: str, payment_id: str, amount: int) -> int:
        refunded = await self.payments.refund(payment_id, amount)
        await self.repo.log(trip_id, "refunded", payment_id=payment_id, amount=refunded)
        return refunded

    async def _refund(self, trip_id: str, amount: int, prefer: str | None = None) -> int:
        """Refund against the payment that funded the booking first, then newest payments."""
        payments = list(reversed(await self.repo.payment_for(trip_id)))
        payments.sort(key=lambda p: p.id != prefer)  # stable: preferred first, rest newest first
        refunded = 0
        for p in payments:
            if refunded >= amount:
                break
            refunded += await self.payments.refund(p.id, amount - refunded)
        await self.repo.log(trip_id, "refunded", amount=refunded)
        return refunded

    async def _failed(self, trip_id, version, step, reason, compensations, base) -> BookingOutcome:
        await self.repo.log(trip_id, "booking_failed", version=version, step=step, reason=reason,
                            compensations=compensations)
        return BookingOutcome(kind=BookingOutcomeKind.FAILED, failed_step=step, message=reason,
                              compensations=compensations, **base)

    # ------------------------------------------------------------ cancellation

    async def refund_quote(self, trip_id: str, components: set[str] | None = None,
                           involuntary: set[str] | None = None) -> RefundQuote:
        now = self.clock.now()
        involuntary = involuntary or set()
        lines = []
        for b in await self.repo.active(trip_id):
            if components and b.component not in components:
                continue
            hours = (b.starts_at - now).total_seconds() / 3600
            if b.component in involuntary:
                refund, rule = b.amount, "full refund: cancelled by the supplier"
            else:
                refund, rule = b.policy.refund_for(b.amount, hours), b.policy.summary
            lines.append(RefundLine(component=b.component, description=b.description,
                                    paid=b.amount, refund=refund, rule=rule))
        return RefundQuote(lines=lines, involuntary=bool(involuntary))

    async def cancel(self, trip_id: str, components: set[str] | None = None,
                     involuntary: set[str] | None = None) -> tuple[RefundQuote, list[str]]:
        """Cancel bookings and refund what each policy allows. Returns what was cancelled and
        the components the supplier refused to cancel (left active, nothing refunded for them)."""
        quote = await self.refund_quote(trip_id, components, involuntary)
        active = {b.component: b for b in await self.repo.active(trip_id)}
        done, failed = [], []
        for line in quote.lines:
            b = active[line.component]
            try:
                await self.supplier.cancel(b.pnr)
            except SupplierError:
                await self.repo.log(trip_id, "cancel_failed", component=b.component, pnr=b.pnr)
                failed.append(b.component)
                continue
            await self.repo.update(b.id, status=BookingStatus.CANCELLED)
            await self.repo.add_refund(b.id, line.refund)
            await self.repo.log(trip_id, "cancelled", component=b.component, pnr=b.pnr,
                                refund=line.refund)
            if line.refund:
                await self._refund(trip_id, line.refund, prefer=b.payment_id)
            done.append(line)
        result = quote.model_copy(update={"lines": done})
        if not await self.repo.active(trip_id):
            await self.repo.set_trip_status(trip_id, "cancelled")
        return result, failed

    # ----------------------------------------------------------------- rebook

    async def rebook(self, trip_id: str, version: int, new: Bookable, request: TripRequest,
                     involuntary: bool = True) -> BookingOutcome:
        """Replace one booked item (after a disruption): book the new one first, then cancel
        the old one, so the traveller is never left with neither."""
        [q] = await self.requote([new], request)
        base = dict(quotes=[q], planned_total=q.planned_price, quoted_total=q.price)
        if not q.available:
            return BookingOutcome(kind=BookingOutcomeKind.UNAVAILABLE, message=q.reason or "", **base)
        old = next((b for b in await self.repo.active(trip_id) if b.component == new.component), None)
        key = f"{trip_id}:v{version}:{new.component}"
        row = await self.repo.upsert(trip_id, version, BookingItem(
            component=new.component, kind=new.kind, supplier_ref=new.supplier_ref,
            description=new.description, amount=q.price, status=BookingStatus.PENDING,
            ticket_status=q.status, starts_at=new.starts_at, policy=q.policy), key)
        step, comp = "hold", []
        hold_id = payment_id = None
        try:
            hold_id = await self.supplier.hold(new.component, new.supplier_ref, q.price)
            step = "payment"
            payment_id = await self.payments.charge(trip_id, q.price, key)
            step = "confirm"
            pnr, ticket = await self.supplier.confirm(new.component, hold_id, new.kind, q.status)
        except (SupplierError, PaymentDeclined) as e:
            await self.repo.update(row.id, status=BookingStatus.FAILED)
            if hold_id:
                await self.supplier.release(hold_id)
                comp.append(f"released the new {new.component} hold")
            if payment_id:
                refunded = await self._refund_payment(trip_id, payment_id, q.price)
                comp.append(f"refunded ₹{refunded:,} to your card")
            comp.append("your original booking is unchanged")
            return await self._failed(trip_id, version, f"rebook:{new.component}:{step}", str(e),
                                      comp, base)
        await self.repo.update(row.id, status=BookingStatus.CONFIRMED, hold_id=hold_id, pnr=pnr,
                               ticket_status=ticket, payment_id=payment_id)
        await self.repo.log(trip_id, "rebooked", component=new.component, pnr=pnr,
                            payment_id=payment_id, amount=q.price)
        refund = 0
        if old is not None and old.id != row.id:
            hours = (old.starts_at - self.clock.now()).total_seconds() / 3600
            refund = old.amount if involuntary else old.policy.refund_for(old.amount, hours)
            try:
                await self.supplier.cancel(old.pnr)
            except SupplierError:
                # The new booking stands; the old one is flagged rather than silently kept.
                await self.repo.log(trip_id, "cancel_failed", component=old.component, pnr=old.pnr,
                                    reason="replaced after disruption; needs manual cancellation")
                item = row.model_copy(update={"status": BookingStatus.CONFIRMED, "pnr": pnr,
                                              "ticket_status": ticket, "hold_id": hold_id,
                                              "payment_id": payment_id})
                return BookingOutcome(kind=BookingOutcomeKind.CONFIRMED, items=[item], charged=q.price,
                                      message=f"the old booking {old.pnr} couldn't be cancelled yet; "
                                              "it's flagged for follow-up and its refund is pending",
                                      **base)
            await self.repo.update(old.id, status=BookingStatus.CANCELLED)
            await self.repo.add_refund(old.id, refund)
            await self.repo.log(trip_id, "cancelled", component=old.component, pnr=old.pnr,
                                refund=refund, reason="replaced after disruption")
            if refund:
                await self._refund(trip_id, refund, prefer=old.payment_id)
        item = row.model_copy(update={"status": BookingStatus.CONFIRMED, "pnr": pnr,
                                      "ticket_status": ticket, "hold_id": hold_id,
                                      "payment_id": payment_id})
        return BookingOutcome(kind=BookingOutcomeKind.CONFIRMED, items=[item], charged=q.price,
                              message=f"refunded ₹{refund:,} for the cancelled booking", **base)
