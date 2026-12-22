"""Provider interfaces. Agents and services depend on these, never on an implementation.

To go live, write e.g. `CleartripFlightProvider` that satisfies `FlightProvider`, register
it in `registry.py`, and set FLIGHT_PROVIDER=cleartrip. Nothing else changes.
"""

import datetime as dt
from typing import Protocol, runtime_checkable

from app.domain.geo import City
from app.domain.search import SearchResult
from app.domain.stay import HotelOffer, HotelSearchQuery, HotelSummary
from app.domain.transport import (
    BusOption,
    BusSearchQuery,
    FlightItinerary,
    FlightSearchQuery,
    TrainOption,
    TrainSearchQuery,
)
from app.domain.weather import DailyWeather


class ProviderError(Exception):
    """Base class for provider failures."""


class InvalidQuery(ProviderError):
    """The query references something that does not exist (unknown airport, city...)."""


class ProviderUnavailable(ProviderError):
    """Upstream is down, timing out or rate limiting. Safe to retry or fall back."""


@runtime_checkable
class FlightProvider(Protocol):
    name: str

    async def search(self, query: FlightSearchQuery) -> SearchResult[FlightItinerary]: ...


@runtime_checkable
class TrainProvider(Protocol):
    name: str

    async def search(self, query: TrainSearchQuery) -> SearchResult[TrainOption]: ...


@runtime_checkable
class BusProvider(Protocol):
    name: str

    async def search(self, query: BusSearchQuery) -> SearchResult[BusOption]: ...


@runtime_checkable
class HotelProvider(Protocol):
    name: str

    async def search(self, query: HotelSearchQuery) -> SearchResult[HotelOffer]: ...

    async def get_hotel(self, hotel_id: int) -> HotelSummary | None: ...


@runtime_checkable
class WeatherProvider(Protocol):
    name: str

    async def daily(self, city: City, start: dt.date, end: dt.date
                    ) -> SearchResult[DailyWeather]: ...
