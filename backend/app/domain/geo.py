"""Places: cities, areas within them, and the airports/stations that serve them."""

from enum import StrEnum

from pydantic import Field

from app.domain.common import Coordinates, DomainModel


class CityTier(StrEnum):
    METRO = "metro"
    LARGE = "large"
    MEDIUM = "medium"
    SMALL = "small"


class Terrain(StrEnum):
    PLAIN = "plain"
    COASTAL = "coastal"
    HILL = "hill"
    MOUNTAIN = "mountain"
    DESERT = "desert"
    ISLAND = "island"


class AirportSize(StrEnum):
    HUB = "hub"
    LARGE = "large"
    MEDIUM = "medium"
    SMALL = "small"


class Area(DomainModel):
    id: int
    city_id: str
    name: str
    location: Coordinates
    tags: tuple[str, ...] = ()


class Airport(DomainModel):
    code: str = Field(min_length=3, max_length=3)
    name: str
    city_id: str | None
    location: Coordinates
    size: AirportSize


class Station(DomainModel):
    code: str
    name: str
    city_id: str | None
    location: Coordinates


class GatewayKind(StrEnum):
    AIRPORT = "airport"
    STATION = "station"


class Gateway(DomainModel):
    """How a city is reached: its own airport/station (distance ~0) or a nearby one by road."""

    kind: GatewayKind
    code: str
    name: str
    road_km: int
    drive_minutes: int
    is_own: bool


class City(DomainModel):
    id: str
    name: str
    state: str
    location: Coordinates
    tier: CityTier
    terrain: Terrain
    tags: tuple[str, ...]
    season: str
    cost_index: float
    aliases: tuple[str, ...] = ()
    airport_code: str | None = None
    station_code: str | None = None


class CityMatch(DomainModel):
    """Result of resolving free text like 'banglore' to a city."""

    city: City
    score: float = Field(ge=0, le=100)
    matched_on: str


class CityResolution(DomainModel):
    query: str
    best: CityMatch | None
    alternatives: tuple[CityMatch, ...] = ()
    ambiguous: bool = False
