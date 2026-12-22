import datetime as dt

import pytest

from app.services.pricing import (
    TRAIN_ADVANCE_RESERVATION_DAYS,
    demand,
    festival_on,
    flight_quote,
    hotel_night_quote,
    train_availability,
    unit_hash,
)

TODAY = dt.date(2026, 12, 22)


def _flight(date: dt.date, today: dt.date = TODAY, season: str = "beach") -> tuple[int, int]:
    return flight_quote(flight_no="IJ101", date=date, today=today, base_fare=6000, seats=186,
                        departure_hour=10, season=season, popularity=1.0)


def test_unit_hash_is_stable_and_in_range() -> None:
    assert unit_hash("a", 1) == unit_hash("a", 1)
    assert unit_hash("a", 1) != unit_hash("a", 2)
    assert all(0 <= unit_hash(i) < 1 for i in range(1000))


def test_quotes_are_deterministic() -> None:
    d = dt.date(2027, 2, 10)
    assert _flight(d) == _flight(d)


def test_fares_rise_as_departure_approaches() -> None:
    travel = dt.date(2027, 3, 10)
    prices = [_flight(travel, today=travel - dt.timedelta(days=n))[0] for n in (60, 30, 14, 7, 2)]
    assert prices == sorted(prices)


def test_seats_fall_as_departure_approaches() -> None:
    travel = dt.date(2027, 3, 10)
    seats = [_flight(travel, today=travel - dt.timedelta(days=n))[1] for n in (60, 30, 7, 1)]
    assert seats == sorted(seats, reverse=True)


def test_beach_peak_season_beats_monsoon() -> None:
    jan = [demand(dt.date(2027, 1, d), "beach", 1.0, "k") for d in range(5, 25)]
    jul = [demand(dt.date(2027, 7, d), "beach", 1.0, "k") for d in range(5, 25)]
    assert sum(jan) / len(jan) > 1.8 * sum(jul) / len(jul)


def test_new_year_is_a_festival_window() -> None:
    assert festival_on(dt.date(2026, 12, 31))[1] == "Christmas & New Year"
    assert festival_on(dt.date(2027, 2, 1)) == (1.0, None)


def test_train_window_and_departed() -> None:
    kwargs = dict(train_no="12001", travel_class="CC", today=TODAY, capacity=480,
                  season="general", popularity=1.0)
    beyond = TODAY + dt.timedelta(days=TRAIN_ADVANCE_RESERVATION_DAYS + 1)
    assert train_availability(date=beyond, **kwargs)[0] == "NOT_OPEN"
    assert train_availability(date=TODAY - dt.timedelta(days=1), **kwargs)[0] == "DEPARTED"


@pytest.mark.parametrize("cls", ["SL", "3A", "2A", "1A"])
def test_train_status_is_valid(cls: str) -> None:
    status, count, prob = train_availability(
        train_no="12601", travel_class=cls, date=dt.date(2026, 12, 30), today=TODAY,
        capacity=300, season="beach", popularity=1.05)
    assert status in {"AVAILABLE", "RAC", "WAITLIST"}
    assert count >= 1
    assert 0 <= prob <= 1
    if status == "AVAILABLE":
        assert prob == 1.0


def test_peak_trains_have_waitlists() -> None:
    statuses = {train_availability(train_no=str(n), travel_class="3A", date=dt.date(2026, 12, 28),
                                   today=TODAY, capacity=300, season="beach", popularity=1.05)[0]
                for n in range(12000, 12060)}
    assert "WAITLIST" in statuses


def test_hotel_new_year_costs_more_than_february() -> None:
    def price(night: dt.date) -> int:
        return hotel_night_quote(room_type_id=1, night=night, today=TODAY, base_price=4000,
                                 total_rooms=40, season="beach", popularity=1.0,
                                 business_city=False)[0]
    assert price(dt.date(2026, 12, 31)) > price(dt.date(2027, 2, 16))
