"""Search queries and offers for flights, trains and buses.

Shapes mirror what real aggregator APIs return (an offer id you can re-price or book later),
so a real adapter can map its payload onto these without callers changing.
"""

import datetime as dt
from enum import StrEnum

from pydantic import Field, computed_field, model_validator

from app.domain.common import INR, DomainModel
from app.domain.policies import CancellationPolicy

# ---------------------------------------------------------------- queries


class FlightSearchQuery(DomainModel):
    origin: str = Field(min_length=3, max_length=3, description="IATA airport code")
    destination: str = Field(min_length=3, max_length=3)
    date: dt.date
    passengers: int = Field(default=1, ge=1, le=9)
    max_stops: int = Field(default=1, ge=0, le=1)

    @model_validator(mode="after")
    def _distinct(self) -> "FlightSearchQuery":
        if self.origin == self.destination:
            raise ValueError("origin and destination must differ")
        return self


class TrainSearchQuery(DomainModel):
    origin: str = Field(description="Station code")
    destination: str
    date: dt.date
    passengers: int = Field(default=1, ge=1, le=6)


class BusSearchQuery(DomainModel):
    origin_city: str = Field(description="City id")
    destination_city: str
    date: dt.date
    passengers: int = Field(default=1, ge=1, le=9)


# ---------------------------------------------------------------- flights


class FareType(StrEnum):
    SAVER = "saver"
    FLEXI = "flexi"


class FlightSegment(DomainModel):
    flight_no: str
    airline_code: str
    airline_name: str
    origin: str
    destination: str
    departure: dt.datetime
    arrival: dt.datetime
    duration_minutes: int
    aircraft_seats: int


class FlightFare(DomainModel):
    fare_type: FareType
    price_per_person: INR
    total_price: INR
    cabin_baggage_kg: int
    checkin_baggage_kg: int
    meal_included: bool
    date_change_fee: INR
    cancellation: CancellationPolicy


class FlightItinerary(DomainModel):
    offer_id: str
    segments: tuple[FlightSegment, ...] = Field(min_length=1)
    fares: tuple[FlightFare, ...] = Field(min_length=1)
    seats_left: int = Field(ge=0)
    self_transfer: bool = False
    """True when a connection mixes airlines: separate tickets, bags re-checked, no protection."""

    @computed_field
    @property
    def stops(self) -> int:
        return len(self.segments) - 1

    @computed_field
    @property
    def departure(self) -> dt.datetime:
        return self.segments[0].departure

    @computed_field
    @property
    def arrival(self) -> dt.datetime:
        return self.segments[-1].arrival

    @computed_field
    @property
    def total_duration_minutes(self) -> int:
        return int((self.arrival - self.departure).total_seconds() // 60)

    @computed_field
    @property
    def cheapest_total(self) -> int:
        return min(f.total_price for f in self.fares)


# ---------------------------------------------------------------- trains


class TrainType(StrEnum):
    VANDE_BHARAT = "vande_bharat"
    SHATABDI = "shatabdi"
    RAJDHANI = "rajdhani"
    SUPERFAST = "superfast"
    EXPRESS = "express"
    TOY_TRAIN = "toy_train"


class TrainClass(StrEnum):
    SL = "SL"  # sleeper, non-AC
    AC3 = "3A"
    AC2 = "2A"
    AC1 = "1A"
    CC = "CC"  # AC chair car
    EC = "EC"  # executive chair car


class AvailabilityStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    RAC = "RAC"  # reservation against cancellation: shared berth, can travel
    WAITLIST = "WAITLIST"
    NOT_OPEN = "NOT_OPEN"  # beyond the advance-reservation window
    DEPARTED = "DEPARTED"


class TrainClassAvailability(DomainModel):
    travel_class: TrainClass
    fare_per_person: INR
    total_fare: INR
    status: AvailabilityStatus
    count: int = Field(ge=0, description="Seats available, RAC number or waitlist position")
    confirm_probability: float = Field(ge=0, le=1)
    cancellation: CancellationPolicy


class TrainOption(DomainModel):
    offer_id: str
    train_no: str
    train_name: str
    train_type: TrainType
    origin: str
    destination: str
    departure: dt.datetime
    arrival: dt.datetime
    duration_minutes: int
    distance_km: int
    classes: tuple[TrainClassAvailability, ...]


# ---------------------------------------------------------------- buses


class BusType(StrEnum):
    AC_SLEEPER = "ac_sleeper"
    AC_SEATER = "ac_seater"
    VOLVO_AC = "volvo_ac"
    NON_AC_SEATER = "non_ac_seater"
    NON_AC_SLEEPER = "non_ac_sleeper"


class BusOption(DomainModel):
    offer_id: str
    operator: str
    bus_type: BusType
    origin_city: str
    destination_city: str
    boarding_point: str
    dropping_point: str
    departure: dt.datetime
    arrival: dt.datetime
    duration_minutes: int
    price_per_person: INR
    total_price: INR
    seats_left: int = Field(ge=0)
    rating: float = Field(ge=1, le=5)
    cancellation: CancellationPolicy
