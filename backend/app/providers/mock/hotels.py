"""Mock hotel provider: per-night pricing and availability across a whole stay."""

import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.db import models as m
from app.domain.common import Coordinates
from app.domain.geo import CityTier
from app.domain.search import SearchResult
from app.domain.stay import (
    HotelOffer,
    HotelSearchQuery,
    HotelSort,
    HotelSummary,
    PropertyType,
    RoomOffer,
)
from app.providers.base import InvalidQuery
from app.services.clock import Clock
from app.services.geo import haversine_km
from app.services.places import PlaceDirectory
from app.services.policies import hotel_policy
from app.services.pricing import hotel_night_quote

NON_REFUNDABLE_DISCOUNT = 0.88


def _summary(h: m.HotelRow) -> HotelSummary:
    return HotelSummary(
        id=h.id, name=h.name, city_id=h.city_id, area_name=h.area.name,
        area_tags=tuple(h.area.tags), property_type=PropertyType(h.property_type),
        stars=h.stars, rating=h.rating, review_count=h.review_count,
        location=Coordinates(lat=h.lat, lon=h.lon), amenities=tuple(h.amenities),
        check_in_time=h.check_in_time, check_out_time=h.check_out_time)


class MockHotelProvider:
    name = "mock"

    def __init__(self, sessions: async_sessionmaker[AsyncSession], places: PlaceDirectory,
                 clock: Clock) -> None:
        self._sessions = sessions
        self._places = places
        self._clock = clock

    async def get_hotel(self, hotel_id: int) -> HotelSummary | None:
        async with self._sessions() as s:
            h = await s.get(m.HotelRow, hotel_id, options=[selectinload(m.HotelRow.area)])
        return _summary(h) if h else None

    async def search(self, query: HotelSearchQuery) -> SearchResult[HotelOffer]:
        city = self._places.city(query.city_id)
        if city is None:
            raise InvalidQuery(f"Unknown city {query.city_id!r}")
        today = self._clock.today()
        if query.check_in < today:
            return SearchResult(notes=["Check-in date is in the past."])

        stmt = (select(m.HotelRow).where(m.HotelRow.city_id == query.city_id)
                .options(selectinload(m.HotelRow.area), selectinload(m.HotelRow.room_types)))
        if query.min_stars:
            stmt = stmt.where(m.HotelRow.stars >= query.min_stars)
        if query.amenities:
            stmt = stmt.where(m.HotelRow.amenities.contains(list(query.amenities)))
        async with self._sessions() as s:
            hotels = (await s.scalars(stmt)).all()

        notes: list[str] = []
        if query.area_tags:
            wanted = set(query.area_tags)
            matching = [h for h in hotels if wanted & set(h.area.tags)]
            if not matching:
                notes.append(f"No properties in areas tagged {sorted(wanted)} in {city.name}.")
            hotels = matching

        business = "business" in city.tags and city.tier in (CityTier.METRO, CityTier.LARGE)
        nights = [query.check_in + dt.timedelta(days=i) for i in range(query.nights)]
        offers: list[HotelOffer] = []
        sold_out = over_budget = 0

        for h in hotels:
            distance = None
            if query.near:
                distance = round(haversine_km(query.near.lat, query.near.lon, h.lat, h.lon), 2)
                if query.radius_km and distance > query.radius_km:
                    continue
            room_offers: list[RoomOffer] = []
            for rt in h.room_types:
                if rt.max_occupancy * query.rooms < query.guests:
                    continue
                quotes = [hotel_night_quote(
                    room_type_id=rt.id, night=n, today=today, base_price=rt.base_price,
                    total_rooms=rt.total_rooms, season=city.season, popularity=1.0,
                    business_city=business) for n in nights]
                if min(left for _, left in quotes) < query.rooms:
                    continue
                prices = tuple(p for p, _ in quotes)
                rooms_left = min(left for _, left in quotes)
                for refundable in (True, False):
                    nightly = prices if refundable else tuple(
                        int(round(p * NON_REFUNDABLE_DISCOUNT, -1)) for p in prices)
                    room_offers.append(RoomOffer(
                        room_type_id=rt.id, room_name=rt.name, max_occupancy=rt.max_occupancy,
                        rooms_left=rooms_left, refundable=refundable,
                        breakfast_included=rt.breakfast_included, nightly_prices=nightly,
                        total_price=sum(nightly) * query.rooms,
                        cancellation=hotel_policy(refundable, rt.free_cancel_hours,
                                                  query.nights)))
            if not room_offers:
                sold_out += 1
                continue
            cheapest_nightly = min(r.total_price for r in room_offers) / query.rooms / query.nights
            if query.max_price_per_night and cheapest_nightly > query.max_price_per_night:
                over_budget += 1
                continue
            room_offers.sort(key=lambda r: r.total_price)
            offers.append(HotelOffer(
                offer_id=f"HT|{h.id}|{query.check_in}|{query.check_out}|{query.rooms}",
                hotel=_summary(h), check_in=query.check_in, check_out=query.check_out,
                rooms=query.rooms, rooms_offers=tuple(room_offers), distance_km=distance))

        key = {
            HotelSort.PRICE: lambda o: (o.cheapest_total, -o.hotel.rating),
            HotelSort.RATING: lambda o: (-o.hotel.rating, o.cheapest_total),
            HotelSort.DISTANCE: lambda o: (o.distance_km or 0, o.cheapest_total),
        }[query.sort]
        offers.sort(key=key)

        if sold_out:
            notes.append(f"{sold_out} matching propert(ies) are fully booked for these dates.")
        if over_budget:
            notes.append(f"{over_budget} propert(ies) are available but above "
                         f"₹{query.max_price_per_night:,}/night.")
        return SearchResult(items=offers[:query.limit], sold_out=sold_out, notes=notes)
