"""In-memory catalog of attractions (small, static, read on every plan)."""

import datetime as dt
from statistics import fmean

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.attraction import Attraction, AttractionCategory, BestTime
from app.domain.common import Coordinates


class AttractionCatalog:
    def __init__(self, attractions: list[Attraction]) -> None:
        self._by_city: dict[str, list[Attraction]] = {}
        for a in attractions:
            self._by_city.setdefault(a.city_id, []).append(a)

    @classmethod
    async def load(cls, sessions: async_sessionmaker[AsyncSession]) -> "AttractionCatalog":
        async with sessions() as s:
            rows = (await s.scalars(select(m.AttractionRow).order_by(m.AttractionRow.id))).all()
        return cls([Attraction(
            id=r.id, city_id=r.city_id, name=r.name, location=Coordinates(lat=r.lat, lon=r.lon),
            category=AttractionCategory(r.category), indoor=r.indoor,
            duration_minutes=r.duration_minutes, opens=r.opens, closes=r.closes,
            closed_days=tuple(r.closed_days), months=tuple(r.months), fee=r.fee,
            must_see=r.must_see, best_time=BestTime(r.best_time)) for r in rows])

    def for_city(self, city_id: str) -> list[Attraction]:
        return list(self._by_city.get(city_id, []))

    def available_during(self, city_id: str, start: dt.date, end: dt.date) -> list[Attraction]:
        """Attractions open on at least one day of the stay."""
        days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        return [a for a in self.for_city(city_id) if any(a.open_on(d) for d in days)]

    def focus_point(self, city_id: str) -> Coordinates | None:
        """Centre of the must-see sights (not day trips): where a hotel is most convenient."""
        core = [a for a in self.for_city(city_id) if a.must_see and not a.is_day_trip]
        core = core or [a for a in self.for_city(city_id) if not a.is_day_trip]
        if not core:
            return None
        return Coordinates(lat=round(fmean(a.location.lat for a in core), 5),
                           lon=round(fmean(a.location.lon for a in core), 5))
