"""What the user asked for, as structured data. Phase 2's intake agent fills this in.

Fields are optional on purpose: the agent builds the request over several turns, and
`missing_fields()` tells it what to ask next.
"""

import datetime as dt
from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.domain.common import INR, TransportMode


class Pace(StrEnum):
    RELAXED = "relaxed"
    BALANCED = "balanced"
    PACKED = "packed"


class TravelStyle(StrEnum):
    BUDGET = "budget"
    COMFORT = "comfort"
    LUXURY = "luxury"


class DietaryPreference(StrEnum):
    ANY = "any"
    VEGETARIAN = "vegetarian"
    VEGAN = "vegan"
    JAIN = "jain"
    HALAL = "halal"


class Travellers(BaseModel):
    model_config = ConfigDict(extra="forbid")

    adults: int = Field(default=1, ge=1, le=9)
    children: int = Field(default=0, ge=0, le=6)
    seniors: int = Field(default=0, ge=0, le=6)

    @property
    def total(self) -> int:
        return self.adults + self.children + self.seniors


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    style: TravelStyle = TravelStyle.COMFORT
    pace: Pace = Pace.BALANCED
    diet: DietaryPreference = DietaryPreference.ANY
    interests: list[str] = Field(default_factory=list)
    preferred_modes: list[TransportMode] = Field(default_factory=list)
    avoid_modes: list[TransportMode] = Field(default_factory=list)
    hotel_area_tags: list[str] = Field(default_factory=list)
    min_hotel_stars: int | None = Field(default=None, ge=1, le=5)
    notes: list[str] = Field(default_factory=list)


class TripRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    origin_city_id: str | None = None
    destination_city_id: str | None = None
    start_date: dt.date | None = None
    end_date: dt.date | None = None
    travellers: Travellers = Field(default_factory=Travellers)
    budget_total: INR | None = Field(default=None, description="Whole trip, all travellers")
    preferences: Preferences = Field(default_factory=Preferences)
    one_way: bool = False

    REQUIRED: ClassVar[tuple[str, ...]] = (
        "origin_city_id", "destination_city_id", "start_date", "end_date")

    @model_validator(mode="after")
    def _dates(self) -> "TripRequest":
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValueError("end_date is before start_date")
        if self.origin_city_id and self.origin_city_id == self.destination_city_id:
            raise ValueError("origin and destination are the same city")
        return self

    def missing_fields(self) -> list[str]:
        missing = [f for f in self.REQUIRED if getattr(self, f) is None]
        if self.one_way and "end_date" in missing and self.start_date:
            missing.remove("end_date")
        return missing

    @property
    def nights(self) -> int | None:
        if self.start_date and self.end_date:
            return (self.end_date - self.start_date).days
        return None
