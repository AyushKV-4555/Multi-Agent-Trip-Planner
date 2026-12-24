"""Weather for the trip dates: Open-Meteo's free 16-day forecast, else 5-year monthly averages.

Weather is advisory: any failure returns an "unavailable" report and the plan carries on.
"""

import datetime as dt
import json
import logging
from functools import lru_cache

import httpx

from app.schemas import Weather, WeatherDay
from app.services.cities import DATA, City

log = logging.getLogger(__name__)
FORECAST_DAYS = 16

WMO = [  # (highest code, summary)
    (0, "Clear"), (3, "Partly cloudy"), (48, "Foggy"), (57, "Drizzle"), (67, "Rain"),
    (77, "Snow"), (82, "Rain showers"), (86, "Snow showers"), (99, "Thunderstorms"),
]


def _summary(code: int) -> str:
    return next((text for top, text in WMO if code <= top), "Cloudy")


@lru_cache
def _normals() -> dict[str, list[dict]]:
    return json.loads((DATA / "climate_normals.json").read_text(encoding="utf-8"))["cities"]


def _dates(start: dt.date, end: dt.date) -> list[dt.date]:
    return [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]


async def _forecast(city: City, start: dt.date, end: dt.date, url: str) -> list[WeatherDay]:
    params = {
        "latitude": city.lat, "longitude": city.lon, "timezone": "Asia/Kolkata",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "start_date": start.isoformat(), "end_date": end.isoformat(),
    }
    async with httpx.AsyncClient(timeout=8) as client:
        resp = await client.get(url, params=params)
        resp.raise_for_status()
        d = resp.json()["daily"]
    return [WeatherDay(date=dt.date.fromisoformat(day), summary=_summary(d["weather_code"][i] or 0),
                       temp_max_c=d["temperature_2m_max"][i], temp_min_c=d["temperature_2m_min"][i],
                       rain_chance=(d["precipitation_probability_max"][i] or 0) / 100, source="forecast")
            for i, day in enumerate(d["time"])]


def _climate(city: City, dates: list[dt.date]) -> list[WeatherDay]:
    months = {m["month"]: m for m in _normals().get(city.id, [])}
    days = []
    for date in dates:
        n = months.get(date.month)
        if not n:
            return []
        rain = n["rainy_day_fraction"]
        summary = ("Snow likely" if n["snow_day_fraction"] >= 0.3 else
                   "Rainy" if rain >= 0.5 else "Some showers" if rain >= 0.25 else "Mostly dry")
        days.append(WeatherDay(date=date, summary=summary, temp_max_c=n["temp_max_c"],
                               temp_min_c=n["temp_min_c"], rain_chance=rain, source="climate"))
    return days


def warnings_for(days: list[WeatherDay]) -> list[str]:
    out = []
    wet = [d for d in days if d.rain_chance >= 0.6]
    if wet:
        out.append(f"Rain likely on {len(wet)} of {len(days)} days: carry an umbrella and keep indoor "
                   "options ready.")
    if any(d.temp_max_c >= 38 for d in days):
        out.append("Very hot afternoons (38°C+): sightsee early morning and evening, stay hydrated.")
    if any(d.temp_min_c <= 5 for d in days):
        out.append("Cold nights (5°C or below): pack warm layers.")
    if any("Snow" in d.summary for d in days):
        out.append("Snow possible: roads can close, keep a buffer day.")
    if any("Thunder" in d.summary for d in days):
        out.append("Thunderstorms forecast: avoid beaches and treks in the afternoon.")
    return out


async def get_weather(city: City, start: dt.date, end: dt.date, today: dt.date,
                      mode: str = "live", url: str = "https://api.open-meteo.com/v1/forecast") -> Weather:
    dates = _dates(start, end)
    days: list[WeatherDay] = []
    note = ""
    horizon = today + dt.timedelta(days=FORECAST_DAYS - 1)
    if mode == "live" and start <= horizon and end >= today:
        try:
            days = await _forecast(city, max(start, today), min(end, horizon), url)
        except (httpx.HTTPError, KeyError, ValueError) as e:
            log.warning("Open-Meteo failed for %s: %s", city.name, e)
            note = "Live forecast unavailable right now. "
    covered = {d.date for d in days}
    rest = [d for d in dates if d not in covered]
    if rest:
        averages = _climate(city, rest)
        if averages:
            days += averages
            note += ("Dates beyond the 16-day forecast use 5-year monthly averages."
                     if not note else "Using 5-year monthly averages instead.")
    days.sort(key=lambda d: d.date)
    if not days:
        return Weather(available=False, note="Weather unavailable for these dates.")
    return Weather(available=True, days=days, warnings=warnings_for(days), note=note.strip())
