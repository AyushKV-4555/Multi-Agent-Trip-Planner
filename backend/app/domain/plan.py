"""The plan the agents build: journeys, stay, day-by-day itinerary, costs and issues."""

import datetime as dt
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field

from app.domain.common import INR, DomainModel, TransportMode
from app.domain.guide import GuideTip
from app.domain.policies import CancellationPolicy
from app.domain.stay import HotelSummary, RoomOffer
from app.domain.trip import TripRequest
from app.domain.weather import DailyWeather

# ------------------------------------------------------------------ transport


class Leg(DomainModel):
    mode: TransportMode
    origin: str
    destination: str
    departure: dt.datetime
    arrival: dt.datetime
    cost: INR
    carrier: str = Field(description="e.g. 'IndiJet IJ1041', '12625 Superfast Express', 'Taxi'")
    offer_id: str | None = None
    booking_class: str | None = None
    status: str | None = None
    confirm_probability: float = Field(default=1.0, ge=0, le=1)
    availability: str | None = Field(default=None, description="As a booking site shows it: "
                                     "'AVL 42', 'RAC 4', 'WL 12', '3 seats left'")

    @computed_field
    @property
    def duration_minutes(self) -> int:
        return int((self.arrival - self.departure).total_seconds() // 60)


class BookingRef(DomainModel):
    """How to re-price and book a journey's ticket with its supplier (taxi legs are paid locally)."""

    kind: Literal["flight", "train", "bus"]
    offer_id: str
    origin: str = Field(description="Airport/station code or city id, as the supplier searches")
    destination: str
    date: dt.date
    passengers: int
    option: str = Field(description="Fare type (saver/flexi), train class or bus type")
    price: INR = Field(description="Ticket price for all passengers when planned")
    starts_at: dt.datetime
    policy: CancellationPolicy


class Journey(DomainModel):
    id: str
    direction: Literal["outbound", "return"]
    legs: tuple[Leg, ...] = Field(min_length=1)
    total_cost: INR
    main_mode: TransportMode
    risk_flags: tuple[str, ...] = ()
    score: float = Field(default=0, description="0-100, higher is better for this traveller")
    summary: str = ""
    booking_ref: BookingRef | None = None

    @computed_field
    @property
    def departure(self) -> dt.datetime:
        return self.legs[0].departure

    @computed_field
    @property
    def arrival(self) -> dt.datetime:
        return self.legs[-1].arrival

    @computed_field
    @property
    def door_to_door_minutes(self) -> int:
        return int((self.arrival - self.departure).total_seconds() // 60)

    @property
    def min_confirm_probability(self) -> float:
        return min(leg.confirm_probability for leg in self.legs)


# ---------------------------------------------------------------------- stay


class StayChoice(DomainModel):
    offer_id: str
    hotel: HotelSummary
    room: RoomOffer
    rooms: int
    check_in: dt.date
    check_out: dt.date
    total_cost: INR
    score: float = 0

    @property
    def nights(self) -> int:
        return (self.check_out - self.check_in).days


# ----------------------------------------------------------------- itinerary


class ActivityKind(StrEnum):
    ATTRACTION = "attraction"
    MEAL = "meal"
    TRANSFER = "transfer"


class Activity(DomainModel):
    kind: ActivityKind
    name: str
    start: dt.datetime
    end: dt.datetime
    attraction_id: int | None = None
    category: str | None = None
    travel_minutes_before: int = 0
    fee_total: INR = 0
    indoor: bool | None = None
    note: str | None = None


class DayKind(StrEnum):
    ARRIVAL = "arrival"
    FULL = "full"
    DEPARTURE = "departure"
    ARRIVAL_AND_DEPARTURE = "arrival_and_departure"


class DayPlan(DomainModel):
    date: dt.date
    kind: DayKind
    activities: tuple[Activity, ...] = ()
    weather: DailyWeather | None = None
    notes: tuple[str, ...] = ()


# --------------------------------------------------------------------- costs


class CostBreakdown(DomainModel):
    outbound: INR = 0
    return_: INR = 0
    stay: INR = 0
    activities: INR = 0
    daily_expenses: INR = Field(default=0, description="Food and local transport estimate")
    budget: INR | None = None

    @computed_field
    @property
    def total(self) -> int:
        return self.outbound + self.return_ + self.stay + self.activities + self.daily_expenses

    @computed_field
    @property
    def remaining(self) -> int | None:
        return None if self.budget is None else self.budget - self.total


# -------------------------------------------------------------------- issues


class Severity(StrEnum):
    ERROR = "error"      # plan is not acceptable as-is: replan or ask the user
    WARNING = "warning"  # acceptable, but the traveller should know
    INFO = "info"


class IssueCode(StrEnum):
    NO_OUTBOUND = "no_outbound"
    NO_RETURN = "no_return"
    NO_STAY = "no_stay"
    OVER_BUDGET = "over_budget"
    WAITLIST_RISK = "waitlist_risk"
    SELF_TRANSFER = "self_transfer"
    LATE_ARRIVAL = "late_arrival"
    EARLY_ARRIVAL = "early_arrival"
    NIGHTS_ADJUSTED = "nights_adjusted"
    SHORT_TRIP = "short_trip"
    OVERNIGHT_BUS_VULNERABLE = "overnight_bus_vulnerable"
    NIGHT_DRIVE = "night_drive"
    BAD_WEATHER = "bad_weather"
    EXTREME_HEAT = "extreme_heat"
    OFF_SEASON = "off_season"
    ITINERARY_RULE = "itinerary_rule"
    DAY_OVERLOADED = "day_overloaded"
    UNSCHEDULED_MUST_SEE = "unscheduled_must_see"


class Issue(DomainModel):
    code: IssueCode
    severity: Severity
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------- plan


class TripPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: int = 1
    request: TripRequest
    outbound: Journey | None = None
    return_journey: Journey | None = None
    stay: StayChoice | None = None
    days: list[DayPlan] = Field(default_factory=list)
    costs: CostBreakdown = Field(default_factory=CostBreakdown)
    issues: list[Issue] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list, description="Why some options are missing")
    tips: list[GuideTip] = Field(default_factory=list, description="Grounded local advice")
    recovery_actions: list[str] = Field(default_factory=list,
                                        description="What the planner changed to make it work")

    @property
    def errors(self) -> list[Issue]:
        return [i for i in self.issues if i.severity is Severity.ERROR]

    @property
    def is_valid(self) -> bool:
        return not self.errors
