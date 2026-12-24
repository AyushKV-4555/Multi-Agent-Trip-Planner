"""Pydantic models shared by the graph, the LLM chains and the API.

The graph state stores their `model_dump(mode="json")` form (plain dicts), which checkpoints
cleanly to Postgres and goes to the browser unchanged.
"""

import datetime as dt
from typing import Literal

from pydantic import BaseModel, Field

Mode = Literal["flight", "train", "bus"]
MODES: tuple[Mode, ...] = ("flight", "train", "bus")


class TripDetails(BaseModel):
    """What the traveller wants. City fields hold city ids (e.g. "goa")."""

    origin: str | None = None
    destination: str | None = None
    start_date: dt.date | None = None
    end_date: dt.date | None = None
    travellers: int | None = None
    budget: int | None = None  # total for the whole group, INR; None = not given
    mode: Mode | None = None
    interests: list[str] = Field(default_factory=list)
    preferences: list[str] = Field(default_factory=list)

    @property
    def nights(self) -> int:
        if self.start_date and self.end_date:
            return (self.end_date - self.start_date).days
        return 0


class UserTurn(BaseModel):
    """Everything one user message can tell us, extracted by the LLM in a single call."""

    intent: Literal["trip_details", "select_option", "question", "confirm", "decline", "other"] = Field(
        description="trip_details: gives or changes trip details. select_option: picks one of the "
                    "numbered options on screen. question: asks about the destination or travel. "
                    "confirm: yes / go ahead / book it. decline: no / not now. other: anything else.")
    origin: str | None = Field(None, description="City the trip starts from, as written.")
    destination: str | None = Field(None, description="City or place to visit, as written.")
    start_date: dt.date | None = Field(None, description="Departure date, YYYY-MM-DD.")
    end_date: dt.date | None = Field(None, description="Return date, YYYY-MM-DD.")
    nights: int | None = Field(None, description="Trip length in nights, if given instead of an end date.")
    travellers: int | None = Field(None, description="Total number of people travelling.")
    budget: int | None = Field(None, description="Total trip budget in rupees for the whole group.")
    no_budget: bool = Field(False, description="True if the user says they have no fixed budget.")
    mode: Mode | None = Field(None, description="Travel mode if stated: flight, train or bus.")
    interests: list[str] | None = Field(None, description="Things they enjoy: beaches, food, temples...")
    preferences: list[str] | None = Field(
        None, description="Constraints or wishes: veg food, budget hotel, pool, kid friendly...")
    option_number: int | None = Field(None, description="1-based number of the option picked.")
    question: str | None = Field(None, description="The question, rewritten as a standalone question.")


class TransportOption(BaseModel):
    id: str
    mode: Mode
    direction: Literal["outbound", "return"]
    operator: str
    number: str
    travel_class: str
    from_city: str
    to_city: str
    from_point: str  # airport / station / bus stand
    to_point: str
    depart: dt.datetime
    arrive: dt.datetime
    duration_min: int
    price: int  # per person, INR
    transfer_note: str | None = None


class HotelOption(BaseModel):
    id: str
    name: str
    city: str
    area: str
    rating: float
    stars: int
    tier: Literal["budget", "mid", "luxury"]
    price_per_night: int  # per room, INR
    max_guests: int  # per room
    rooms: int  # rooms needed for this group
    amenities: list[str]
    tags: list[str]


class Budget(BaseModel):
    transport: int
    hotel: int
    local_transport: int
    food: int
    total: int
    budget: int | None
    nights: int
    over_by: int = 0  # 0 when within budget or no budget given

    @property
    def within(self) -> bool:
        return self.over_by == 0


class WeatherDay(BaseModel):
    date: dt.date
    summary: str
    temp_max_c: float
    temp_min_c: float
    rain_chance: float  # 0..1
    source: Literal["forecast", "climate"]


class Weather(BaseModel):
    available: bool
    days: list[WeatherDay] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    note: str = ""


class Activity(BaseModel):
    time: str = Field(description="Approximate start time, e.g. 09:30")
    title: str = Field(description="Place or activity")
    details: str = Field(description="One or two sentences: what to do, and any practical tip")


class DayPlan(BaseModel):
    day: int
    date: dt.date
    title: str = Field(description="Short theme for the day")
    activities: list[Activity]
    meals: list[str] = Field(description="Breakfast, lunch and dinner suggestions")
    tip: str = Field(description="One travel tip for the day (weather, transport, timing)")


class Itinerary(BaseModel):
    days: list[DayPlan]
    tips: list[str] = Field(default_factory=list, description="General tips for this trip")
