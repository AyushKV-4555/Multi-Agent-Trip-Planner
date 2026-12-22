"""Live 16-day forecast from Open-Meteo (free, no API key)."""

import asyncio
import datetime as dt

import httpx

from app.domain.geo import City
from app.domain.search import SearchResult
from app.domain.weather import DailyWeather, WeatherCondition, WeatherSource
from app.providers.base import ProviderUnavailable

FORECAST_HORIZON_DAYS = 15  # today + 15 = 16 days


def condition_from_wmo(code: int) -> WeatherCondition:
    """Map WMO weather interpretation codes to our coarse conditions."""
    if code == 0:
        return WeatherCondition.CLEAR
    if code in (1, 2):
        return WeatherCondition.PARTLY_CLOUDY
    if code == 3:
        return WeatherCondition.CLOUDY
    if code in (45, 48):
        return WeatherCondition.FOG
    if 51 <= code <= 57:
        return WeatherCondition.DRIZZLE
    if code in (65, 67, 82):
        return WeatherCondition.HEAVY_RAIN
    if 61 <= code <= 67 or 80 <= code <= 82:
        return WeatherCondition.RAIN
    if 71 <= code <= 77 or code in (85, 86):
        return WeatherCondition.SNOW
    if code >= 95:
        return WeatherCondition.THUNDERSTORM
    return WeatherCondition.CLOUDY


class OpenMeteoForecastProvider:
    name = "open_meteo"

    def __init__(self, client: httpx.AsyncClient, url: str, max_retries: int = 2) -> None:
        self._client = client
        self._url = url
        self._max_retries = max_retries

    async def daily(self, city: City, start: dt.date, end: dt.date) -> SearchResult[DailyWeather]:
        params = {
            "latitude": city.location.lat, "longitude": city.location.lon,
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
                     "precipitation_probability_max",
            "start_date": start.isoformat(), "end_date": end.isoformat(),
            "timezone": "Asia/Kolkata",
        }
        data = await self._get(params)
        d = data["daily"]
        days = []
        for i, day in enumerate(d["time"]):
            prob = d["precipitation_probability_max"][i]
            days.append(DailyWeather(
                date=dt.date.fromisoformat(day),
                temp_max_c=d["temperature_2m_max"][i], temp_min_c=d["temperature_2m_min"][i],
                precipitation_mm=max(0.0, d["precipitation_sum"][i] or 0.0),
                rain_probability=(prob or 0) / 100,
                condition=condition_from_wmo(d["weather_code"][i] or 0),
                source=WeatherSource.FORECAST))
        return SearchResult(items=days)

    async def _get(self, params: dict) -> dict:
        last_error: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                resp = await self._client.get(self._url, params=params)
                if resp.status_code == 429 or resp.status_code >= 500:
                    raise ProviderUnavailable(f"Open-Meteo returned {resp.status_code}")
                resp.raise_for_status()
                return resp.json()
            except (httpx.TransportError, ProviderUnavailable) as e:
                last_error = e
                if attempt < self._max_retries:
                    await asyncio.sleep(0.5 * 2 ** attempt)
            except (httpx.HTTPStatusError, ValueError) as e:
                raise ProviderUnavailable(f"Open-Meteo error: {e}") from e
        raise ProviderUnavailable(f"Open-Meteo unreachable: {last_error}") from last_error
