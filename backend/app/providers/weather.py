"""Climate-normal weather and the resilient forecast -> climate fallback wrapper."""

import datetime as dt

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.geo import City
from app.domain.search import SearchResult
from app.domain.weather import DailyWeather, WeatherCondition, WeatherSource
from app.providers.base import ProviderUnavailable, WeatherProvider
from app.providers.real.open_meteo import FORECAST_HORIZON_DAYS
from app.services.clock import Clock


def _dates(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


class ClimateWeatherProvider:
    """Monthly averages: always available offline, good enough for planning far ahead."""

    name = "climate"

    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions
        self._normals: dict[tuple[str, int], m.ClimateNormalRow] | None = None

    async def _load(self) -> dict[tuple[str, int], m.ClimateNormalRow]:
        if self._normals is None:
            async with self._sessions() as s:
                rows = (await s.scalars(select(m.ClimateNormalRow))).all()
            self._normals = {(r.city_id, r.month): r for r in rows}
        return self._normals

    async def daily(self, city: City, start: dt.date, end: dt.date) -> SearchResult[DailyWeather]:
        normals = await self._load()
        days = []
        for date in _dates(start, end):
            n = normals.get((city.id, date.month))
            if n is None:
                raise ProviderUnavailable(f"No climate normals for {city.name}")
            if n.snow_day_fraction >= 0.3 and n.temp_min_c <= 1:
                cond = WeatherCondition.SNOW
            elif n.precipitation_mm >= 15:
                cond = WeatherCondition.HEAVY_RAIN
            elif n.rainy_day_fraction >= 0.5:
                cond = WeatherCondition.RAIN
            elif n.rainy_day_fraction >= 0.25:
                cond = WeatherCondition.PARTLY_CLOUDY
            else:
                cond = WeatherCondition.CLEAR
            days.append(DailyWeather(
                date=date, temp_max_c=n.temp_max_c, temp_min_c=n.temp_min_c,
                precipitation_mm=n.precipitation_mm, rain_probability=n.rainy_day_fraction,
                condition=cond, source=WeatherSource.CLIMATE_NORMAL))
        return SearchResult(items=days)


class ResilientWeatherProvider:
    """Live forecast inside the forecast horizon, climate normals beyond it or on failure."""

    name = "resilient"

    def __init__(self, forecast: WeatherProvider, climate: WeatherProvider, clock: Clock) -> None:
        self._forecast = forecast
        self._climate = climate
        self._clock = clock

    async def daily(self, city: City, start: dt.date, end: dt.date) -> SearchResult[DailyWeather]:
        today = self._clock.today()
        horizon = today + dt.timedelta(days=FORECAST_HORIZON_DAYS)
        notes: list[str] = []
        days: list[DailyWeather] = []

        f_start, f_end = max(start, today), min(end, horizon)
        if f_start <= f_end:
            try:
                days += (await self._forecast.daily(city, f_start, f_end)).items
            except ProviderUnavailable as e:
                notes.append(f"Live forecast unavailable ({e}); using climate averages.")

        covered = {d.date for d in days}
        rest = [d for d in _dates(start, end) if d not in covered]
        if rest:
            try:
                climate = await self._climate.daily(city, rest[0], rest[-1])
                days += [d for d in climate.items if d.date not in covered]
                if any(d > horizon for d in rest):
                    notes.append("Dates beyond the 16-day forecast use 5-year monthly averages.")
            except ProviderUnavailable as e:
                # Weather is advisory: never fail the plan over it, just say what's missing.
                notes.append(f"No weather data for {len(rest)} day(s): {e}.")

        days.sort(key=lambda d: d.date)
        return SearchResult(items=days, notes=notes)
