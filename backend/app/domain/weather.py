"""Daily weather, from a live forecast or long-term climate averages."""

import datetime as dt
from enum import StrEnum

from pydantic import Field

from app.domain.common import DomainModel


class WeatherSource(StrEnum):
    FORECAST = "forecast"
    CLIMATE_NORMAL = "climate_normal"
    """Monthly average from 10 years of history. Used beyond the forecast horizon."""


class WeatherCondition(StrEnum):
    CLEAR = "clear"
    PARTLY_CLOUDY = "partly_cloudy"
    CLOUDY = "cloudy"
    FOG = "fog"
    DRIZZLE = "drizzle"
    RAIN = "rain"
    HEAVY_RAIN = "heavy_rain"
    THUNDERSTORM = "thunderstorm"
    SNOW = "snow"


class DailyWeather(DomainModel):
    date: dt.date
    temp_max_c: float
    temp_min_c: float
    precipitation_mm: float = Field(ge=0)
    rain_probability: float = Field(ge=0, le=1)
    condition: WeatherCondition
    source: WeatherSource

    @property
    def is_wet(self) -> bool:
        return self.rain_probability >= 0.6 or self.precipitation_mm >= 5

    @property
    def is_extreme_heat(self) -> bool:
        return self.temp_max_c >= 40

    @property
    def is_freezing(self) -> bool:
        return self.temp_min_c <= 0
