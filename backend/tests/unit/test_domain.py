import datetime as dt

import pytest
from pydantic import ValidationError

from app.domain.policies import CancellationPolicy, CancellationRule
from app.domain.stay import HotelSearchQuery
from app.domain.transport import FlightSearchQuery
from app.domain.trip import TripRequest
from app.services.policies import flight_policy, hotel_policy, train_policy


def test_trip_request_reports_missing_fields() -> None:
    r = TripRequest(origin_city_id="delhi")
    assert r.missing_fields() == ["destination_city_id", "start_date", "end_date"]
    r.destination_city_id = "goa"
    r.start_date = dt.date(2027, 1, 10)
    assert r.missing_fields() == ["end_date"]
    r.one_way = True
    assert r.missing_fields() == []


def test_trip_request_rejects_bad_dates_and_same_city() -> None:
    with pytest.raises(ValidationError):
        TripRequest(start_date=dt.date(2027, 1, 10), end_date=dt.date(2027, 1, 5))
    with pytest.raises(ValidationError):
        TripRequest(origin_city_id="goa", destination_city_id="goa")


def test_flight_query_rejects_same_airport() -> None:
    with pytest.raises(ValidationError):
        FlightSearchQuery(origin="DEL", destination="DEL", date=dt.date(2027, 1, 1))


@pytest.mark.parametrize("kwargs", [
    {"check_in": dt.date(2027, 1, 5), "check_out": dt.date(2027, 1, 5)},
    {"check_in": dt.date(2027, 1, 5), "check_out": dt.date(2027, 3, 5)},
    {"check_in": dt.date(2027, 1, 5), "check_out": dt.date(2027, 1, 7), "guests": 9, "rooms": 2},
    {"check_in": dt.date(2027, 1, 5), "check_out": dt.date(2027, 1, 7), "radius_km": 2},
])
def test_hotel_query_validation(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        HotelSearchQuery(city_id="goa", **kwargs)


def test_refund_tiers() -> None:
    saver = flight_policy("saver", full_service=False)
    assert saver.refund_for(6000, hours_before_start=100) == 6000 - 3500
    assert saver.refund_for(6000, hours_before_start=10) == 6000 - 4000
    assert saver.refund_for(6000, hours_before_start=1) == 0
    assert flight_policy("flexi", False).refund_for(6000, 100) == 6000 - 999
    train = train_policy("3A")
    assert train.refund_for(2000, 72) == 2000 - 180
    assert train.refund_for(2000, 20) == 1500
    assert train.refund_for(2000, 2) == 0


def test_refund_never_negative() -> None:
    assert flight_policy("saver", False).refund_for(2000, 100) == 0


def test_hotel_policy_charges_first_night_after_free_window() -> None:
    p = hotel_policy(refundable=True, free_cancel_hours=48, nights=4)
    assert p.refund_for(8000, 72) == 8000
    assert p.refund_for(8000, 10) == 6000
    assert hotel_policy(refundable=False, free_cancel_hours=48, nights=4).refund_for(8000, 72) == 0


def test_policy_rules_must_be_ordered() -> None:
    with pytest.raises(ValidationError):
        CancellationPolicy(refundable=True, summary="x", rules=(
            CancellationRule(hours_before=2, refund_pct=50),
            CancellationRule(hours_before=48, refund_pct=100)))
