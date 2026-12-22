"""Persistence for bookings, payments and the audit trail."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.booking import BookingItem, BookingStatus
from app.domain.policies import CancellationPolicy


def _item(r: m.BookingRow) -> BookingItem:
    return BookingItem(id=r.id, component=r.component, kind=r.kind, supplier_ref=r.supplier_ref,
                       description=r.description, amount=r.amount, status=BookingStatus(r.status),
                       pnr=r.pnr, hold_id=r.hold_id, payment_id=r.payment_id, ticket_status=r.ticket_status,
                       starts_at=r.starts_at, policy=CancellationPolicy.model_validate(r.policy))


class BookingRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def upsert(self, trip_id: str, version: int, item: BookingItem, key: str) -> BookingItem:
        """Record intent before calling the supplier. A retry with the same key reuses the row;
        a row already confirmed is returned untouched (never booked twice)."""
        async with self._sessions.begin() as s:
            row = await s.scalar(select(m.BookingRow).where(m.BookingRow.idempotency_key == key))
            if row is None:
                row = m.BookingRow(trip_id=trip_id, plan_version=version, idempotency_key=key,
                                   refunded=0)
                s.add(row)
            elif row.status == BookingStatus.CONFIRMED:
                return _item(row)
            row.component, row.kind, row.supplier_ref = item.component, item.kind, item.supplier_ref
            row.description, row.amount, row.status = item.description, item.amount, item.status
            row.starts_at, row.policy = item.starts_at, item.policy.model_dump(mode="json")
            row.pnr, row.hold_id, row.ticket_status = None, None, item.ticket_status
            await s.flush()
            return _item(row)

    async def update(self, booking_id: int, **fields) -> None:
        async with self._sessions.begin() as s:
            row = await s.get(m.BookingRow, booking_id)
            for k, v in fields.items():
                setattr(row, k, v.value if isinstance(v, BookingStatus) else v)

    async def add_refund(self, booking_id: int, amount: int) -> None:
        async with self._sessions.begin() as s:
            row = await s.get(m.BookingRow, booking_id)
            row.refunded += amount

    async def active(self, trip_id: str) -> list[BookingItem]:
        """Confirmed bookings currently held by the traveller."""
        async with self._sessions() as s:
            rows = await s.scalars(select(m.BookingRow).where(
                m.BookingRow.trip_id == trip_id, m.BookingRow.status == BookingStatus.CONFIRMED.value)
                .order_by(m.BookingRow.id))
            return [_item(r) for r in rows]

    async def payment_for(self, trip_id: str) -> list[m.PaymentRow]:
        async with self._sessions() as s:
            return list(await s.scalars(select(m.PaymentRow).where(m.PaymentRow.trip_id == trip_id)
                                        .order_by(m.PaymentRow.created_at)))

    async def log(self, trip_id: str, type_: str, **detail) -> None:
        async with self._sessions.begin() as s:
            s.add(m.BookingEventRow(trip_id=trip_id, type=type_, detail=detail))

    async def count_events(self, trip_id: str, type_: str, **match) -> int:
        return sum(1 for t, d in await self.events(trip_id)
                   if t == type_ and all(d.get(k) == v for k, v in match.items()))

    async def events(self, trip_id: str) -> list[tuple[str, dict]]:
        async with self._sessions() as s:
            rows = await s.scalars(select(m.BookingEventRow).where(m.BookingEventRow.trip_id == trip_id)
                                   .order_by(m.BookingEventRow.id))
            return [(r.type, r.detail) for r in rows]

    async def set_trip_status(self, trip_id: str, status: str) -> None:
        async with self._sessions.begin() as s:
            trip = await s.get(m.TripRow, trip_id)
            trip.status = status
