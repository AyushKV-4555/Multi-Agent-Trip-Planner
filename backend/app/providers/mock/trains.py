"""Mock train provider: IRCTC-style availability (AVAILABLE / RAC / WAITLIST / NOT_OPEN)."""

import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.search import SearchResult
from app.domain.transport import (
    AvailabilityStatus,
    TrainClass,
    TrainClassAvailability,
    TrainOption,
    TrainSearchQuery,
    TrainType,
)
from app.providers.base import InvalidQuery
from app.services.clock import IST, Clock
from app.services.places import PlaceDirectory
from app.services.policies import train_policy
from app.services.pricing import TRAIN_ADVANCE_RESERVATION_DAYS, train_availability


class MockTrainProvider:
    name = "mock"

    def __init__(self, sessions: async_sessionmaker[AsyncSession], places: PlaceDirectory,
                 clock: Clock) -> None:
        self._sessions = sessions
        self._places = places
        self._clock = clock

    async def search(self, query: TrainSearchQuery) -> SearchResult[TrainOption]:
        for code in (query.origin, query.destination):
            if code not in self._places.stations:
                raise InvalidQuery(f"Unknown station code {code!r}")
        today = self._clock.today()
        now = self._clock.now()
        if query.date < today:
            return SearchResult(notes=["Departure date is in the past."])

        async with self._sessions() as s:
            rows = (await s.scalars(select(m.TrainRow).where(
                m.TrainRow.origin == query.origin,
                m.TrainRow.destination == query.destination))).all()

        season, popularity = self._places.route_demand_profile(
            self._places.served_city(query.origin), self._places.served_city(query.destination))

        items: list[TrainOption] = []
        for t in rows:
            if query.date.weekday() not in t.days_of_week:
                continue
            dep = dt.datetime.combine(query.date, t.departure_time, tzinfo=IST)
            if dep < now:
                continue
            classes = []
            for cls, info in t.classes.items():
                status, count, prob = train_availability(
                    train_no=t.train_no, travel_class=cls, date=query.date, today=today,
                    capacity=info["capacity"], season=season, popularity=popularity)
                if status == "AVAILABLE" and count < query.passengers:
                    # Not enough berths for the whole group: the rest go on the waitlist.
                    status, count, prob = "WAITLIST", query.passengers - count, 0.5
                classes.append(TrainClassAvailability(
                    travel_class=TrainClass(cls), fare_per_person=info["fare"],
                    total_fare=info["fare"] * query.passengers,
                    status=AvailabilityStatus(status), count=count, confirm_probability=prob,
                    cancellation=train_policy(cls)))
            items.append(TrainOption(
                offer_id=f"TR|{query.date}|{t.train_no}", train_no=t.train_no,
                train_name=t.name, train_type=TrainType(t.train_type), origin=t.origin,
                destination=t.destination, departure=dep,
                arrival=dep + dt.timedelta(minutes=t.duration_minutes),
                duration_minutes=t.duration_minutes, distance_km=t.distance_km,
                classes=tuple(classes)))

        items.sort(key=lambda o: o.departure)
        notes: list[str] = []
        if not rows:
            notes.append(f"No direct trains between {query.origin} and {query.destination}.")
        elif not items:
            notes.append("Trains on this route do not run on this date.")
        days_ahead = (query.date - today).days
        if days_ahead > TRAIN_ADVANCE_RESERVATION_DAYS:
            opens = query.date - dt.timedelta(days=TRAIN_ADVANCE_RESERVATION_DAYS)
            notes.append(f"Reservations open {TRAIN_ADVANCE_RESERVATION_DAYS} days before "
                         f"departure (on {opens.isoformat()}).")
        elif items and all(c.status != AvailabilityStatus.AVAILABLE
                           for o in items for c in o.classes):
            notes.append("No confirmed berths left; only RAC/waitlist tickets are available.")
        return SearchResult(items=items, notes=notes)
