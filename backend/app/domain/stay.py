"""Hotel search and offers."""

import datetime as dt
from enum import StrEnum

from pydantic import Field, computed_field, model_validator

from app.domain.common import INR, Coordinates, DomainModel
from app.domain.policies import CancellationPolicy


class PropertyType(StrEnum):
    HOSTEL = "hostel"
    GUEST_HOUSE = "guest_house"
    HOTEL = "hotel"
    RESORT = "resort"
    HERITAGE = "heritage"
    HOUSEBOAT = "houseboat"
    CAMP = "camp"


class HotelSort(StrEnum):
    PRICE = "price"
    RATING = "rating"
    DISTANCE = "distance"


class HotelSearchQuery(DomainModel):
    city_id: str
    check_in: dt.date
    check_out: dt.date
    guests: int = Field(default=2, ge=1, le=12)
    rooms: int = Field(default=1, ge=1, le=6)
    max_price_per_night: INR | None = None
    min_stars: int | None = Field(default=None, ge=1, le=5)
    area_tags: tuple[str, ...] = Field(
        default=(), description="Only areas with any of these tags (e.g. beach, near_station)")
    amenities: tuple[str, ...] = Field(default=(), description="Required amenities (all)")
    near: Coordinates | None = None
    radius_km: float | None = Field(default=None, gt=0)
    sort: HotelSort = HotelSort.PRICE
    limit: int = Field(default=10, ge=1, le=50)

    @model_validator(mode="after")
    def _validate(self) -> "HotelSearchQuery":
        if self.check_out <= self.check_in:
            raise ValueError("check_out must be after check_in")
        if (self.check_out - self.check_in).days > 30:
            raise ValueError("stays longer than 30 nights are not supported")
        if self.guests > self.rooms * 4:
            raise ValueError("at most 4 guests per room")
        if self.radius_km is not None and self.near is None:
            raise ValueError("radius_km requires near")
        return self

    @property
    def nights(self) -> int:
        return (self.check_out - self.check_in).days


class HotelSummary(DomainModel):
    id: int
    name: str
    city_id: str
    area_name: str
    area_tags: tuple[str, ...]
    property_type: PropertyType
    stars: int = Field(ge=1, le=5)
    rating: float = Field(ge=1, le=5)
    review_count: int
    location: Coordinates
    amenities: tuple[str, ...]
    check_in_time: dt.time
    check_out_time: dt.time


class RoomOffer(DomainModel):
    room_type_id: int
    room_name: str
    max_occupancy: int
    rooms_left: int
    refundable: bool
    breakfast_included: bool
    nightly_prices: tuple[INR, ...]
    total_price: INR = Field(description="All rooms, all nights")
    cancellation: CancellationPolicy


class HotelOffer(DomainModel):
    offer_id: str
    hotel: HotelSummary
    check_in: dt.date
    check_out: dt.date
    rooms: int
    rooms_offers: tuple[RoomOffer, ...] = Field(min_length=1)
    distance_km: float | None = None

    @computed_field
    @property
    def cheapest_total(self) -> int:
        return min(r.total_price for r in self.rooms_offers)
