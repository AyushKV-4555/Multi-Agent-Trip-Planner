"""Flight, train and bus providers across the situations the planner must handle."""

import datetime as dt

import pytest

from app.domain.transport import (
    AvailabilityStatus,
    BusSearchQuery,
    FareType,
    FlightSearchQuery,
    TrainSearchQuery,
)
from app.providers.base import InvalidQuery
from tests.integration.conftest import TODAY

pytestmark = pytest.mark.integration


# ------------------------------------------------------------------ flights

async def test_direct_flights_with_saver_and_flexi_fares(flights) -> None:
    r = await flights.search(FlightSearchQuery(origin="DEL", destination="GOI",
                                               date=dt.date(2027, 1, 15), passengers=2))
    direct = [i for i in r.items if i.stops == 0]
    assert direct
    for it in direct:
        saver, flexi = it.fares
        assert saver.fare_type is FareType.SAVER and flexi.fare_type is FareType.FLEXI
        assert flexi.price_per_person > saver.price_per_person
        assert saver.total_price == saver.price_per_person * 2
        assert it.seats_left >= 2
        assert it.arrival > it.departure


async def test_search_is_deterministic(flights) -> None:
    q = FlightSearchQuery(origin="BOM", destination="BLR", date=dt.date(2027, 2, 3))
    assert (await flights.search(q)) == (await flights.search(q))


async def test_new_year_costs_more_than_mid_january(flights) -> None:
    async def cheapest(date: dt.date) -> int:
        r = await flights.search(FlightSearchQuery(origin="DEL", destination="GOI", date=date,
                                                   max_stops=0))
        return min(i.cheapest_total for i in r.items)
    assert await cheapest(dt.date(2026, 12, 29)) > 1.5 * await cheapest(dt.date(2027, 1, 20))


async def test_seasonal_airport_out_of_season_explains_why(flights) -> None:
    r = await flights.search(FlightSearchQuery(origin="DEL", destination="JSA",
                                               date=dt.date(2027, 7, 10)))
    assert r.empty
    assert any("seasonal" in n for n in r.notes)


async def test_no_direct_route_finds_valid_connection(flights) -> None:
    r = await flights.search(FlightSearchQuery(origin="IXZ", destination="JAI",
                                               date=dt.date(2027, 1, 20)))
    assert r.items and all(i.stops == 1 for i in r.items)
    assert any("No direct flights" in n for n in r.notes)
    for it in r.items:
        first, second = it.segments
        assert first.destination == second.origin
        layover = (second.departure - first.arrival).total_seconds() / 60
        assert (120 if it.self_transfer else 60) <= layover <= 360


async def test_past_date_and_unknown_airport(flights) -> None:
    r = await flights.search(FlightSearchQuery(origin="DEL", destination="BOM",
                                               date=TODAY - dt.timedelta(days=1)))
    assert r.empty and "past" in r.notes[0]
    with pytest.raises(InvalidQuery):
        await flights.search(FlightSearchQuery(origin="XXX", destination="BOM", date=TODAY))


async def test_same_day_respects_booking_cutoff(flights, clock) -> None:
    r = await flights.search(FlightSearchQuery(origin="DEL", destination="BOM", date=TODAY))
    cutoff = clock.now() + dt.timedelta(hours=2)
    assert all(i.departure >= cutoff for i in r.items)


# ------------------------------------------------------------------- trains

async def test_trains_have_class_availability(trains) -> None:
    r = await trains.search(TrainSearchQuery(origin="NDLS", destination="MAO",
                                             date=dt.date(2027, 1, 5)))
    assert r.items
    for t in r.items:
        assert t.classes
        assert t.arrival - t.departure == dt.timedelta(minutes=t.duration_minutes)


async def test_reservation_window_not_open(trains) -> None:
    r = await trains.search(TrainSearchQuery(origin="NDLS", destination="JP",
                                             date=TODAY + dt.timedelta(days=75)))
    assert r.items
    assert all(c.status is AvailabilityStatus.NOT_OPEN for t in r.items for c in t.classes)
    assert any("open 60 days" in n for n in r.notes)


async def test_peak_week_has_waitlists(trains) -> None:
    r = await trains.search(TrainSearchQuery(origin="NDLS", destination="MAO",
                                             date=dt.date(2026, 12, 28)))
    statuses = {c.status for t in r.items for c in t.classes}
    assert AvailabilityStatus.WAITLIST in statuses
    wl = [c for t in r.items for c in t.classes if c.status is AvailabilityStatus.WAITLIST]
    assert all(0 < c.confirm_probability < 1 for c in wl)


async def test_heritage_toy_train_to_shimla(trains) -> None:
    r = await trains.search(TrainSearchQuery(origin="KLK", destination="SML",
                                             date=dt.date(2027, 1, 10)))
    assert r.items and all(t.train_type.value == "toy_train" for t in r.items)


# -------------------------------------------------------------------- buses

async def test_hill_town_reachable_by_overnight_bus(buses) -> None:
    r = await buses.search(BusSearchQuery(origin_city="delhi", destination_city="manali",
                                          date=dt.date(2027, 1, 15)))
    assert r.items
    assert all(13 * 60 <= b.duration_minutes <= 17 * 60 for b in r.items)


async def test_closed_mountain_highway_in_winter(buses) -> None:
    winter = await buses.search(BusSearchQuery(origin_city="manali", destination_city="leh",
                                               date=dt.date(2027, 1, 15)))
    assert winter.empty and any("seasonal" in n for n in winter.notes)
    summer = await buses.search(BusSearchQuery(origin_city="manali", destination_city="leh",
                                               date=dt.date(2027, 7, 15)))
    assert summer.items


async def test_unknown_city_raises(buses) -> None:
    with pytest.raises(InvalidQuery):
        await buses.search(BusSearchQuery(origin_city="atlantis", destination_city="goa",
                                          date=TODAY))
