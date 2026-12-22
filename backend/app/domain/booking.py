"""Booking: what was reserved with whom, what it cost, and what a cancellation would refund."""

import datetime as dt
from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, Field

from app.domain.policies import CancellationPolicy

Component = Literal["outbound", "return", "stay"]


class BookingStatus(StrEnum):
    PENDING = "pending"        # intent recorded, supplier not called yet
    HELD = "held"              # inventory held, not paid
    CONFIRMED = "confirmed"
    RELEASED = "released"      # hold given back (saga compensation)
    CANCELLED = "cancelled"
    FAILED = "failed"


class Quote(BaseModel):
    """Live price and availability of a planned item, just before booking."""

    component: Component
    available: bool
    price: int = 0
    planned_price: int
    policy: CancellationPolicy | None = None
    status: str | None = None            # train availability, e.g. AVAILABLE / WAITLIST
    confirm_probability: float = 1.0
    reason: str | None = None

    @property
    def change(self) -> int:
        return self.price - self.planned_price


class BookingItem(BaseModel):
    id: int | None = None
    component: Component
    kind: Literal["flight", "train", "bus", "hotel"]
    supplier_ref: str = Field(description="Offer id at the supplier")
    description: str
    amount: int
    status: BookingStatus
    pnr: str | None = None
    hold_id: str | None = None
    payment_id: str | None = None
    ticket_status: str | None = Field(None, description="e.g. CNF, RAC 4, WL 12")
    starts_at: dt.datetime
    policy: CancellationPolicy


class BookingOutcomeKind(StrEnum):
    CONFIRMED = "confirmed"
    PRICE_CHANGED = "price_changed"  # needs the traveller's decision; nothing charged
    UNAVAILABLE = "unavailable"      # something sold out since planning; nothing charged
    FAILED = "failed"                # a step failed; everything done so far was undone


class BookingOutcome(BaseModel):
    kind: BookingOutcomeKind
    items: list[BookingItem] = Field(default_factory=list)
    quotes: list[Quote] = Field(default_factory=list)
    charged: int = 0
    planned_total: int = 0
    quoted_total: int = 0
    failed_step: str | None = None
    message: str = ""
    compensations: list[str] = Field(default_factory=list)


class RefundLine(BaseModel):
    component: Component
    description: str
    paid: int
    refund: int
    rule: str


class RefundQuote(BaseModel):
    lines: list[RefundLine]
    involuntary: bool = False

    @property
    def total_paid(self) -> int:
        return sum(x.paid for x in self.lines)

    @property
    def total_refund(self) -> int:
        return sum(x.refund for x in self.lines)


class DisruptionKind(StrEnum):
    CANCELLED = "cancelled"                  # supplier cancelled a flight/train/bus
    DELAYED = "delayed"
    WAITLIST_NOT_CONFIRMED = "waitlist_not_confirmed"
    HOTEL_OVERBOOKED = "hotel_overbooked"


class Disruption(BaseModel):
    kind: DisruptionKind
    component: Component
    delay_minutes: int = 0
    note: str = ""
