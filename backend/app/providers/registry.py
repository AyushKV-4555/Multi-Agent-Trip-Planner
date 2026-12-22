"""Build the provider set from settings. The one place that knows concrete implementations."""

from dataclasses import dataclass

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.providers.base import (
    BusProvider,
    FlightProvider,
    HotelProvider,
    TrainProvider,
    WeatherProvider,
)
from app.providers.mock.buses import MockBusProvider
from app.providers.mock.flights import MockFlightProvider
from app.providers.mock.hotels import MockHotelProvider
from app.providers.mock.trains import MockTrainProvider
from app.providers.real.open_meteo import OpenMeteoForecastProvider
from app.providers.weather import ClimateWeatherProvider, ResilientWeatherProvider
from app.services.clock import Clock
from app.services.places import PlaceDirectory


@dataclass
class Providers:
    places: PlaceDirectory
    flights: FlightProvider
    trains: TrainProvider
    buses: BusProvider
    hotels: HotelProvider
    weather: WeatherProvider


async def build_providers(
    settings: Settings,
    sessions: async_sessionmaker[AsyncSession],
    clock: Clock,
    http: httpx.AsyncClient,
) -> Providers:
    places = await PlaceDirectory.load(sessions)

    # Only "mock" exists today; real adapters add branches here, keyed by the setting.
    flights = {"mock": MockFlightProvider}[settings.flight_provider](sessions, places, clock)
    trains = {"mock": MockTrainProvider}[settings.train_provider](sessions, places, clock)
    buses = {"mock": MockBusProvider}[settings.bus_provider](sessions, places, clock)
    hotels = {"mock": MockHotelProvider}[settings.hotel_provider](sessions, places, clock)

    climate = ClimateWeatherProvider(sessions)
    weather: WeatherProvider
    if settings.weather_provider == "open_meteo":
        forecast = OpenMeteoForecastProvider(http, settings.open_meteo_forecast_url,
                                             settings.http_max_retries)
        weather = ResilientWeatherProvider(forecast, climate, clock)
    else:
        weather = climate

    return Providers(places=places, flights=flights, trains=trains, buses=buses, hotels=hotels,
                     weather=weather)
