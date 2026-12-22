from collections import defaultdict

import pytest

from app.data.generator.dataset import Dataset, build_dataset
from app.data.generator.network import SEASONAL_AIRPORTS


@pytest.fixture(scope="module")
def data() -> Dataset:
    return build_dataset(42)


def test_same_seed_same_data_different_seed_different_data(data: Dataset) -> None:
    assert build_dataset(42).fingerprint() == data.fingerprint()
    assert build_dataset(7).fingerprint() != data.fingerprint()


def test_every_city_has_budget_and_upscale_hotels(data: Dataset) -> None:
    stars = defaultdict(set)
    for h in data.hotels:
        stars[h["city_id"]].add(h["stars"])
    for c in data.cities:
        assert min(stars[c["id"]]) <= 2, c["id"]
        assert max(stars[c["id"]]) >= 4, c["id"]


def test_every_area_has_a_hotel(data: Dataset) -> None:
    areas_with_hotels = {h["area_id"] for h in data.hotels}
    assert {a["id"] for a in data.areas} <= areas_with_hotels


def test_every_hotel_has_rooms(data: Dataset) -> None:
    hotels_with_rooms = {r["hotel_id"] for r in data.room_types}
    assert {h["id"] for h in data.hotels} == hotels_with_rooms
    assert all(r["base_price"] > 0 and r["total_rooms"] >= 1 for r in data.room_types)


def test_every_airport_has_flights_both_ways(data: Dataset) -> None:
    out = {f["origin"] for f in data.flights}
    inn = {f["destination"] for f in data.flights}
    for a in data.airports:
        assert a["code"] in out and a["code"] in inn, a["code"]
    assert all(f["origin"] != f["destination"] for f in data.flights)


def test_flight_numbers_unique(data: Dataset) -> None:
    numbers = [f["flight_no"] for f in data.flights]
    assert len(numbers) == len(set(numbers))


def test_seasonal_airports_only_operate_in_season(data: Dataset) -> None:
    for f in data.flights:
        for code, months in SEASONAL_AIRPORTS.items():
            if code in (f["origin"], f["destination"]):
                assert set(f["operating_months"]) == set(months)


def test_every_city_is_reachable(data: Dataset) -> None:
    """Each city needs a gateway (own or nearby airport/station) or a bus."""
    gw = {g["city_id"] for g in data.gateways}
    bus = {b["origin_city"] for b in data.buses} & {b["destination_city"] for b in data.buses}
    for c in data.cities:
        assert c["id"] in gw or c["id"] in bus, c["id"]


def test_road_only_towns_have_buses_and_nearby_gateways(data: Dataset) -> None:
    road_only = [c["id"] for c in data.cities if not c["airport_code"] and not c["station_code"]]
    assert {"manali", "rishikesh", "darjeeling", "ooty", "munnar"} <= set(road_only)
    bus_cities = {b["origin_city"] for b in data.buses}
    for cid in road_only:
        assert cid in bus_cities, cid
        assert any(g["city_id"] == cid and not g["is_own"] for g in data.gateways), cid


def test_leh_road_is_seasonal(data: Dataset) -> None:
    leh = [b for b in data.buses if "leh" in (b["origin_city"], b["destination_city"])]
    assert leh
    assert all(1 not in b["operating_months"] for b in leh)


def test_train_numbers_unique_and_classes_priced(data: Dataset) -> None:
    numbers = [t["train_no"] for t in data.trains]
    assert len(numbers) == len(set(numbers))
    for t in data.trains:
        assert t["classes"]
        assert all(c["fare"] > 0 and c["capacity"] > 0 for c in t["classes"].values())
