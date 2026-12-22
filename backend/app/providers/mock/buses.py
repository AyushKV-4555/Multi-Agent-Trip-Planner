"""Mock intercity bus provider."""

import calendar
import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.search import SearchResult
from app.domain.transport import BusOption, BusSearchQuery, BusType
from app.providers.base import InvalidQuery
from app.services.clock import IST, Clock
from app.services.places import PlaceDirectory
from app.services.policies import bus_policy
from app.services.pricing import bus_quote


class MockBusProvider:
    name = "mock"

    def __init__(self, sessions: async_sessionmaker[AsyncSession], places: PlaceDirectory,
                 clock: Clock) -> None:
        self._sessions = sessions
        self._places = places
        self._clock = clock

    async def search(self, query: BusSearchQuery) -> SearchResult[BusOption]:
        origin = self._places.city(query.origin_city)
        dest = self._places.city(query.destination_city)
        if origin is None or dest is None:
            missing = query.origin_city if origin is None else query.destination_city
            raise InvalidQuery(f"Unknown city {missing!r}")
        today = self._clock.today()
        if query.date < today:
            return SearchResult(notes=["Departure date is in the past."])

        async with self._sessions() as s:
            rows = (await s.scalars(select(m.BusRouteRow).where(
                m.BusRouteRow.origin_city == query.origin_city,
                m.BusRouteRow.destination_city == query.destination_city))).all()

        season, popularity = self._places.route_demand_profile(origin, dest)
        now = self._clock.now()
        items: list[BusOption] = []
        sold_out = 0
        for r in rows:
            if (query.date.month not in r.operating_months
                    or query.date.weekday() not in r.days_of_week):
                continue
            dep = dt.datetime.combine(query.date, r.departure_time, tzinfo=IST)
            if dep < now:
                continue
            price, seats = bus_quote(route_id=r.id, date=query.date, today=today,
                                     base_fare=r.base_fare, seats=r.seats, season=season,
                                     popularity=popularity)
            if seats < query.passengers:
                sold_out += 1
                continue
            items.append(BusOption(
                offer_id=f"BU|{query.date}|{r.id}", operator=r.operator,
                bus_type=BusType(r.bus_type), origin_city=r.origin_city,
                destination_city=r.destination_city, boarding_point=r.boarding_point,
                dropping_point=r.dropping_point, departure=dep,
                arrival=dep + dt.timedelta(minutes=r.duration_minutes),
                duration_minutes=r.duration_minutes, price_per_person=price,
                total_price=price * query.passengers, seats_left=seats, rating=r.rating,
                cancellation=bus_policy()))

        items.sort(key=lambda b: (b.departure, b.total_price))
        notes: list[str] = []
        if not rows:
            notes.append(f"No direct buses between {origin.name} and {dest.name}.")
        elif not items and not sold_out:
            months = sorted({mo for r in rows for mo in r.operating_months})
            if query.date.month not in months:
                names = ", ".join(calendar.month_abbr[mo] for mo in months)
                notes.append(f"This road route is seasonal; buses run in: {names}.")
        if sold_out:
            notes.append(f"{sold_out} bus(es) sold out for {query.passengers} passenger(s).")
        return SearchResult(items=items, sold_out=sold_out, notes=notes)
