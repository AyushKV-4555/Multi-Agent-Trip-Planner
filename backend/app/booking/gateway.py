"""Supplier and payment gateways: the booking side of the provider layer.

The interfaces mirror what real suppliers expose (re-price, hold, confirm, release, cancel;
charge, refund with idempotency keys). The mocks re-price through the same search providers
the planner uses, so a booking sees exactly the inventory and prices a real re-check would.

FaultInjector makes failures reproducible for tests and demos:
    "price:outbound=+15%"   price rose since planning
    "requote:stay=sold_out" item no longer available
    "hold:return=error"     supplier fails to hold
    "confirm:stay=error"    supplier fails at confirmation (after payment!)
    "payment=declined"      card declined
    "cancel=error"          supplier fails to cancel

Price rules describe the market and persist. Every other rule fires once, like a real transient
failure, so "try again" can succeed; a sold-out item stays sold out.
"""

import secrets
from dataclasses import dataclass, field
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.booking import Component, Quote
from app.domain.plan import BookingRef, StayChoice
from app.domain.stay import HotelSearchQuery, HotelSort
from app.domain.transport import (
    AvailabilityStatus,
    BusSearchQuery,
    FlightSearchQuery,
    TrainSearchQuery,
)
from app.domain.trip import TripRequest
from app.providers.base import ProviderError
from app.providers.registry import Providers
from app.services.costs import rooms_needed


class SupplierError(Exception):
    def __init__(self, code: str, message: str = "") -> None:
        super().__init__(message or code)
        self.code = code


class PaymentDeclined(Exception):
    pass


@dataclass
class FaultInjector:
    rules: dict[str, str] = field(default_factory=dict)

    @classmethod
    def parse(cls, specs: list[str] | tuple[str, ...]) -> "FaultInjector":
        rules = {}
        for spec in specs:
            key, _, value = spec.partition("=")
            rules[key.strip()] = value.strip()
        return cls(rules)

    def get(self, op: str, component: str | None = None) -> str | None:
        return self.rules.get(f"{op}:{component}") if component else self.rules.get(op)

    def fire(self, op: str, component: str | None = None) -> str | None:
        """Like get, but the rule is used up."""
        key = f"{op}:{component}" if component else op
        return self.rules.pop(key, None)

    def price_factor(self, component: str) -> float:
        v = self.get("price", component)
        return 1 + float(v.rstrip("%")) / 100 if v else 1.0

    def clear(self, op: str, component: str | None = None) -> None:
        self.rules.pop(f"{op}:{component}" if component else op, None)


class SupplierGateway(Protocol):
    async def requote_journey(self, component: Component, ref: BookingRef) -> Quote: ...
    async def requote_stay(self, stay: StayChoice, request: TripRequest) -> Quote: ...
    async def hold(self, component: Component, supplier_ref: str, amount: int) -> str: ...
    async def confirm(self, component: Component, hold_id: str, kind: str,
                      ticket_status: str | None) -> tuple[str, str | None]: ...
    async def release(self, hold_id: str) -> None: ...
    async def cancel(self, pnr: str) -> None: ...


class PaymentGateway(Protocol):
    async def charge(self, trip_id: str, amount: int, idempotency_key: str) -> str: ...
    async def refund(self, payment_id: str, amount: int) -> int: ...


def _ticket_status(status: AvailabilityStatus, count: int) -> str:
    return {AvailabilityStatus.AVAILABLE: "CNF", AvailabilityStatus.RAC: f"RAC {count}",
            AvailabilityStatus.WAITLIST: f"WL {count}"}.get(status, status.value)


class MockSupplierGateway:
    def __init__(self, providers: Providers, faults: FaultInjector | None = None) -> None:
        self._p = providers
        self.faults = faults or FaultInjector()
        self._holds: dict[str, tuple[str, int]] = {}
        self._gone: set[str] = set()  # offers that sold out since planning

    async def requote_journey(self, component: Component, ref: BookingRef) -> Quote:
        base = dict(component=component, planned_price=ref.price)
        if fault := self.faults.fire("requote", component):
            self._gone.add(ref.offer_id)
            return Quote(**base, available=False, reason=fault.replace("_", " "))
        if ref.offer_id in self._gone:
            return Quote(**base, available=False, reason="sold out")
        try:
            if ref.kind == "flight":
                r = await self._p.flights.search(FlightSearchQuery(
                    origin=ref.origin, destination=ref.destination, date=ref.date,
                    passengers=ref.passengers))
                it = next((x for x in r.items if x.offer_id == ref.offer_id), None)
                fare = next((f for f in it.fares if f.fare_type.value == ref.option), None) if it else None
                if fare is None or it.seats_left < ref.passengers:
                    return Quote(**base, available=False, reason="the flight is sold out")
                price, policy, status, prob = fare.total_price, fare.cancellation, "CNF", 1.0
            elif ref.kind == "train":
                r = await self._p.trains.search(TrainSearchQuery(
                    origin=ref.origin, destination=ref.destination, date=ref.date,
                    passengers=ref.passengers))
                t = next((x for x in r.items if x.offer_id == ref.offer_id), None)
                c = next((c for c in t.classes if c.travel_class.value == ref.option), None) if t else None
                if c is None or c.status in (AvailabilityStatus.NOT_OPEN, AvailabilityStatus.DEPARTED):
                    return Quote(**base, available=False, reason="the train class can't be booked")
                price, policy = c.total_fare, c.cancellation
                status, prob = _ticket_status(c.status, c.count), c.confirm_probability
            else:
                r = await self._p.buses.search(BusSearchQuery(
                    origin_city=ref.origin, destination_city=ref.destination, date=ref.date,
                    passengers=ref.passengers))
                b = next((x for x in r.items if x.offer_id == ref.offer_id), None)
                if b is None or b.seats_left < ref.passengers:
                    return Quote(**base, available=False, reason="the bus is full")
                price, policy, status, prob = b.total_price, b.cancellation, "CNF", 1.0
        except ProviderError as e:
            return Quote(**base, available=False, reason=f"supplier error: {e}")
        price = int(round(price * self.faults.price_factor(component), -1))
        return Quote(**base, available=True, price=price, policy=policy, status=status,
                     confirm_probability=prob)

    async def requote_stay(self, stay: StayChoice, request: TripRequest) -> Quote:
        base = dict(component="stay", planned_price=stay.total_cost)
        if fault := self.faults.fire("requote", "stay"):
            self._gone.add(stay.offer_id)
            return Quote(**base, available=False, reason=fault.replace("_", " "))
        if stay.offer_id in self._gone:
            return Quote(**base, available=False, reason="sold out")
        try:
            r = await self._p.hotels.search(HotelSearchQuery(
                city_id=stay.hotel.city_id, check_in=stay.check_in, check_out=stay.check_out,
                guests=request.travellers.total, rooms=rooms_needed(request.travellers),
                sort=HotelSort.PRICE, limit=50))
        except ProviderError as e:
            return Quote(**base, available=False, reason=f"supplier error: {e}")
        offer = next((o for o in r.items if o.hotel.id == stay.hotel.id), None)
        room = next((x for x in offer.rooms_offers if x.room_type_id == stay.room.room_type_id
                     and x.refundable == stay.room.refundable), None) if offer else None
        if room is None:
            return Quote(**base, available=False, reason="the room is no longer available")
        price = int(round(room.total_price * self.faults.price_factor("stay"), -1))
        return Quote(**base, available=True, price=price, policy=room.cancellation, status="CNF")

    async def hold(self, component: Component, supplier_ref: str, amount: int) -> str:
        if fault := self.faults.fire("hold", component):
            raise SupplierError(fault, f"supplier could not hold the {component}: {fault}")
        hold_id = "H-" + secrets.token_hex(5)
        self._holds[hold_id] = (supplier_ref, amount)
        return hold_id

    async def confirm(self, component: Component, hold_id: str, kind: str,
                      ticket_status: str | None) -> tuple[str, str | None]:
        if fault := self.faults.fire("confirm", component):
            raise SupplierError(fault, f"supplier failed to confirm the {component}: {fault}")
        self._holds.pop(hold_id, None)
        if kind == "train":
            pnr = "".join(secrets.choice("0123456789") for _ in range(10))  # IRCTC-style
        elif kind == "hotel":
            pnr = "HB-" + secrets.token_hex(3).upper()
        else:
            pnr = "".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(6))
        return pnr, ticket_status

    async def release(self, hold_id: str) -> None:
        self._holds.pop(hold_id, None)

    async def cancel(self, pnr: str) -> None:
        if self.faults.fire("cancel"):
            raise SupplierError("cancel_failed", "supplier could not cancel")


class MockPaymentGateway:
    """Idempotent: charging twice with the same key returns the first payment."""

    def __init__(self, sessions: async_sessionmaker[AsyncSession],
                 faults: FaultInjector | None = None) -> None:
        self._sessions = sessions
        self.faults = faults or FaultInjector()

    async def charge(self, trip_id: str, amount: int, idempotency_key: str) -> str:
        async with self._sessions.begin() as s:
            existing = await s.scalar(select(m.PaymentRow).where(
                m.PaymentRow.idempotency_key == idempotency_key))
            if existing:
                return existing.id
            if self.faults.fire("payment"):
                raise PaymentDeclined("the card was declined")
            pay_id = "PAY-" + secrets.token_hex(6).upper()
            s.add(m.PaymentRow(id=pay_id, trip_id=trip_id, idempotency_key=idempotency_key,
                               amount=amount, refunded=0, status="captured"))
            return pay_id

    async def refund(self, payment_id: str, amount: int) -> int:
        async with self._sessions.begin() as s:
            p = await s.get(m.PaymentRow, payment_id, with_for_update=True)
            amount = max(0, min(amount, p.amount - p.refunded))
            p.refunded += amount
            p.status = "refunded" if p.refunded >= p.amount else "partially_refunded"
            return amount
