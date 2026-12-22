"""Hotels, the place directory and weather fallback."""

import datetime as dt

import pytest

from app.domain.common import Coordinates
from app.domain.geo import City, GatewayKind
from app.domain.search import SearchResult
from app.domain.stay import HotelSearchQuery, HotelSort
from app.domain.weather import DailyWeather, WeatherSource
from app.providers.base import ProviderUnavailable
from app.providers.weather import ClimateWeatherProvider, ResilientWeatherProvider
from tests.integration.conftest import TODAY

pytestmark = pytest.mark.integration


# ------------------------------------------------------------------- hotels

async def test_area_filter_and_multi_night_pricing(hotels) -> None:
    q = HotelSearchQuery(city_id="goa", check_in=dt.date(2027, 1, 15),
                         check_out=dt.date(2027, 1, 18), area_tags=("beach",))
    r = await hotels.search(q)
    assert r.items
    for o in r.items:
        assert "beach" in o.hotel.area_tags
        for room in o.rooms_offers:
            assert len(room.nightly_prices) == 3
            assert room.total_price == sum(room.nightly_prices)
    totals = [o.cheapest_total for o in r.items]
    assert totals == sorted(totals)


async def test_non_refundable_is_cheaper(hotels) -> None:
    r = await hotels.search(HotelSearchQuery(city_id="jaipur", check_in=dt.date(2027, 2, 1),
                                             check_out=dt.date(2027, 2, 3)))
    offer = r.items[0]
    by_room: dict[int, dict[bool, int]] = {}
    for room in offer.rooms_offers:
        by_room.setdefault(room.room_type_id, {})[room.refundable] = room.total_price
    for prices in by_room.values():
        assert prices[False] < prices[True]


async def test_group_needs_enough_capacity(hotels) -> None:
    r = await hotels.search(HotelSearchQuery(city_id="udaipur", check_in=dt.date(2027, 2, 10),
                                             check_out=dt.date(2027, 2, 12), guests=5, rooms=2))
    assert r.items
    for o in r.items:
        assert all(room.max_occupancy * 2 >= 5 and room.rooms_left >= 2 for room in o.rooms_offers)


async def test_budget_cap_is_respected_and_explained(hotels) -> None:
    cap = 2500
    r = await hotels.search(HotelSearchQuery(city_id="mumbai", check_in=dt.date(2027, 2, 1),
                                             check_out=dt.date(2027, 2, 3), max_price_per_night=cap))
    for o in r.items:
        assert o.cheapest_total / 2 <= cap
    assert any("above" in n for n in r.notes)


async def test_impossible_area_explained(hotels) -> None:
    r = await hotels.search(HotelSearchQuery(city_id="manali", check_in=dt.date(2027, 1, 15),
                                             check_out=dt.date(2027, 1, 17), area_tags=("beach",)))
    assert r.empty and "No properties" in r.notes[0]


async def test_near_and_radius(hotels, places) -> None:
    area = next(a for a in places.areas_in("delhi") if a.name == "Connaught Place")
    r = await hotels.search(HotelSearchQuery(
        city_id="delhi", check_in=dt.date(2027, 2, 1), check_out=dt.date(2027, 2, 2),
        near=area.location, radius_km=3, sort=HotelSort.DISTANCE))
    assert r.items
    distances = [o.distance_km for o in r.items]
    assert distances == sorted(distances) and max(distances) <= 3


async def test_vegetarian_city_hotels(hotels) -> None:
    r = await hotels.search(HotelSearchQuery(city_id="rishikesh", check_in=dt.date(2027, 3, 1),
                                             check_out=dt.date(2027, 3, 3), amenities=("pure_veg",)))
    assert r.items and all("pure_veg" in o.hotel.amenities for o in r.items)


# ------------------------------------------------------------------- places

async def test_places_directory(places) -> None:
    assert places.served_city("IXB").id == "darjeeling"
    assert places.served_city("KUU").id == "manali"
    manali_air = places.gateways_for("manali", GatewayKind.AIRPORT)
    assert manali_air[0].code == "KUU" and not manali_air[0].is_own
    goa = places.gateways_for("goa")
    assert any(g.is_own and g.code == "GOI" for g in goa)
    season, _ = places.route_demand_profile(places.city("delhi"), places.city("goa"))
    assert season == "beach"
    season, _ = places.route_demand_profile(places.city("goa"), places.city("delhi"))
    assert season == "beach"  # the leisure end drives demand both ways


# ------------------------------------------------------------------ weather

class _DownForecast:
    name = "down"

    async def daily(self, city, start, end):
        raise ProviderUnavailable("timeout")


class _FakeForecast:
    name = "fake"

    async def daily(self, city: City, start: dt.date, end: dt.date) -> SearchResult[DailyWeather]:
        days = [start + dt.timedelta(days=i) for i in range((end - start).days + 1)]
        return SearchResult(items=[DailyWeather(
            date=d, temp_max_c=30, temp_min_c=20, precipitation_mm=0, rain_probability=0.1,
            condition="clear", source=WeatherSource.FORECAST) for d in days])


async def test_forecast_then_climate_beyond_horizon(sessions, places, clock) -> None:
    w = ResilientWeatherProvider(_FakeForecast(), ClimateWeatherProvider(sessions), clock)
    r = await w.daily(places.city("goa"), TODAY + dt.timedelta(days=14), TODAY + dt.timedelta(days=18))
    sources = [d.source for d in r.items]
    assert sources[:2] == [WeatherSource.FORECAST] * 2
    assert sources[2:] == [WeatherSource.CLIMATE_NORMAL] * 3
    assert any("16-day" in n for n in r.notes)


async def test_forecast_outage_falls_back_to_climate(sessions, places, clock) -> None:
    w = ResilientWeatherProvider(_DownForecast(), ClimateWeatherProvider(sessions), clock)
    r = await w.daily(places.city("delhi"), TODAY, TODAY + dt.timedelta(days=2))
    assert len(r.items) == 3
    assert all(d.source is WeatherSource.CLIMATE_NORMAL for d in r.items)
    assert any("unavailable" in n for n in r.notes)


async def test_missing_weather_never_fails(sessions, clock) -> None:
    nowhere = City(id="nowhere", name="Nowhere", state="X", location=Coordinates(lat=0, lon=0),
                   tier="small", terrain="plain", tags=(), season="general", cost_index=1.0)
    w = ResilientWeatherProvider(_DownForecast(), ClimateWeatherProvider(sessions), clock)
    r = await w.daily(nowhere, TODAY, TODAY)
    assert r.empty and r.notes


async def test_climate_reflects_monsoon(sessions, places) -> None:
    c = ClimateWeatherProvider(sessions)
    july = (await c.daily(places.city("goa"), dt.date(2027, 7, 15), dt.date(2027, 7, 15))).items[0]
    jan = (await c.daily(places.city("goa"), dt.date(2027, 1, 15), dt.date(2027, 1, 15))).items[0]
    assert july.is_wet and not jan.is_wet
