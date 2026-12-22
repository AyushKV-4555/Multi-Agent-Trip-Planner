"""Things to do at a destination, with the facts a scheduler needs."""

import datetime as dt
from enum import StrEnum

from pydantic import Field

from app.domain.common import INR, Coordinates, DomainModel


class AttractionCategory(StrEnum):
    HERITAGE = "heritage"
    MUSEUM = "museum"
    SPIRITUAL = "spiritual"
    NATURE = "nature"
    BEACH = "beach"
    LAKE = "lake"
    VIEWPOINT = "viewpoint"
    MARKET = "market"
    ADVENTURE = "adventure"
    WILDLIFE = "wildlife"
    PARK = "park"
    FOOD = "food"
    NIGHTLIFE = "nightlife"
    EXPERIENCE = "experience"


class BestTime(StrEnum):
    MORNING = "morning"
    AFTERNOON = "afternoon"
    EVENING = "evening"
    SUNSET = "sunset"
    NIGHT = "night"
    ANY = "any"


class Attraction(DomainModel):
    id: int
    city_id: str
    name: str
    location: Coordinates
    category: AttractionCategory
    indoor: bool
    duration_minutes: int = Field(gt=0)
    opens: dt.time
    closes: dt.time
    closed_days: tuple[int, ...] = Field(default=(), description="0=Mon .. 6=Sun")
    months: tuple[int, ...] = Field(default=(), description="Operating months; empty = all year")
    fee: INR = 0
    must_see: bool = False
    best_time: BestTime = BestTime.ANY

    def open_on(self, date: dt.date) -> bool:
        if date.weekday() in self.closed_days:
            return False
        return not self.months or date.month in self.months

    @property
    def is_day_trip(self) -> bool:
        return self.duration_minutes >= 360
