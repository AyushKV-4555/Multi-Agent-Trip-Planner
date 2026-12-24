"""Unit tests for the plain-Python services: providers, budget, weather, validation, parsing, RAG."""

import datetime as dt

import httpx
import pytest

from app.schemas import Itinerary, TripDetails
from app.services import budget, hotels, transport, weather
from app.services.cities import get_cities
from app.services.llm import answer, quick_parse
from app.services.validation import detail_problems, missing_details, validate_plan

C = get_cities()
FEB10, FEB14 = dt.date(2027, 2, 10), dt.date(2027, 2, 14)


def test_city_lookup_handles_aliases_and_typos():
    assert C.find("Bombay").id == "mumbai"
    assert C.find("bangalore").id == "bengaluru"
    assert C.find("Udhagamandalam").id == "ooty" or C.find("Ooty").id == "ooty"
    assert C.find("jaipure").id == "jaipur"
    assert C.find("Kasol") is None


def test_transport_rules_are_explainable():
    cards = {c["mode"]: c for c in transport.mode_summary(C.get("delhi"), C.get("agra"), FEB10)}
    assert cards["flight"]["reason"] == "Too close to fly" and cards["train"]["available"]
    island = {c["mode"]: c for c in transport.mode_summary(C.get("kolkata"), C.get("port_blair"), FEB10)}
    assert island["flight"]["available"] and not island["train"]["available"] and not island["bus"]["available"]
    # Ooty has no airport of its own: flights use Coimbatore with a road-transfer note.
    flight = transport.search("flight", C.get("delhi"), C.get("ooty"), FEB10)[0]
    assert "Coimbatore" in flight.to_point and "Ooty" in flight.transfer_note


def test_transport_search_is_deterministic_and_consistent():
    a = transport.search("train", C.get("mumbai"), C.get("goa"), FEB10)
    assert a == transport.search("train", C.get("mumbai"), C.get("goa"), FEB10)
    for o in a:
        assert o.arrive - o.depart == dt.timedelta(minutes=o.duration_min)
        assert o.depart.date() == FEB10 and o.price > 0
    assert [o.depart for o in a] == sorted(o.depart for o in a)


def test_hotels_fit_group_and_preferences():
    found = hotels.search(C.get("goa"), FEB10, travellers=5, preferences=["pool", "family"])
    assert len(found) == 5
    for h in found:
        assert h.rooms * h.max_guests >= 5
    cheap = hotels.search(C.get("goa"), FEB10, travellers=2, preferences=[], max_per_night=3000)
    assert cheap[0].price_per_night * cheap[0].rooms <= 3000


def _plan(mode="train", hotel_index=0):
    out = transport.search(mode, C.get("mumbai"), C.get("goa"), FEB10)[0]
    back = transport.search(mode, C.get("goa"), C.get("mumbai"), FEB14, "return")[-1]
    stay = hotels.all_for(C.get("goa"), FEB10, 2)[hotel_index]
    return out, back, stay


def test_budget_arithmetic():
    out, back, stay = _plan()
    b = budget.calculate(C.get("goa"), 2, 4, out, back, stay, budget=50000)
    assert b.transport == (out.price + back.price) * 2
    assert b.hotel == stay.price_per_night * stay.rooms * 4
    assert b.total == b.transport + b.hotel + b.food + b.local_transport
    assert b.over_by == max(0, b.total - 50000)
    assert budget.calculate(C.get("goa"), 2, 4, out, back, stay, budget=None).over_by == 0


def test_optimiser_prefers_fewest_changes_within_budget():
    out, back, lux = _plan(mode="flight", hotel_index=8)  # a luxury hotel
    current = budget.calculate(C.get("goa"), 2, 4, out, back, lux, None)
    limit = current.total - 10000
    outs = transport.search("flight", C.get("mumbai"), C.get("goa"), FEB10)
    backs = transport.search("flight", C.get("goa"), C.get("mumbai"), FEB14, "return")
    s, lowest = budget.optimise(C.get("goa"), 2, 4, limit, (out, back, lux), outs, backs,
                                hotels.all_for(C.get("goa"), FEB10, 2))
    assert s.budget.total <= limit and s.saving >= 10000
    assert len(s.changes) == 1 and s.changes[0].startswith("hotel")  # only the hotel had to change
    assert lowest <= s.budget.total
    none, lowest = budget.optimise(C.get("goa"), 2, 4, 3000, (out, back, lux), outs, backs,
                                   hotels.all_for(C.get("goa"), FEB10, 2))
    assert none is None and lowest > 3000


async def test_weather_forecast_climate_fallback_and_warnings(monkeypatch):
    goa = C.get("goa")
    today = dt.date(2027, 2, 8)

    def handler(request: httpx.Request) -> httpx.Response:
        days = ["2027-02-10", "2027-02-11"]
        return httpx.Response(200, json={"daily": {
            "time": days, "weather_code": [0, 95], "temperature_2m_max": [31, 39.5],
            "temperature_2m_min": [21, 24], "precipitation_probability_max": [10, 80]}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(weather.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw))
    w = await weather.get_weather(goa, dt.date(2027, 2, 10), dt.date(2027, 2, 11), today)
    assert [d.source for d in w.days] == ["forecast", "forecast"] and w.days[1].summary == "Thunderstorms"
    assert any("38°C" in x for x in w.warnings) and any("Rain likely" in x for x in w.warnings)

    far = await weather.get_weather(goa, dt.date(2027, 7, 10), dt.date(2027, 7, 12), today)
    assert far.available and {d.source for d in far.days} == {"climate"} and "averages" in far.note
    assert any("Rain likely" in x for x in far.warnings)  # Goa in July: monsoon

    def broken(request):
        return httpx.Response(503)

    monkeypatch.setattr(weather.httpx, "AsyncClient",
                        lambda **kw: real_client(transport=httpx.MockTransport(broken), **kw))
    down = await weather.get_weather(goa, dt.date(2027, 2, 10), dt.date(2027, 2, 11), today)
    assert down.available and "unavailable" in down.note and down.days[0].source == "climate"


def test_detail_validation():
    d = TripDetails(origin="goa", destination="goa", start_date=dt.date(2027, 1, 1),
                    end_date=dt.date(2027, 1, 1), travellers=12)
    problems = " ".join(detail_problems(d, today=dt.date(2027, 1, 10)))
    assert "same" in problems and "past" in problems and "after the departure" in problems
    assert "1 to 9" in problems
    assert missing_details(TripDetails(destination="goa")) == ["origin", "dates", "travellers"]


def test_plan_validation_finds_each_kind_of_issue():
    out, back, stay = _plan()
    d = TripDetails(origin="mumbai", destination="goa", start_date=FEB10, end_date=FEB14, travellers=2,
                    budget=10000)
    stale = budget.calculate(C.get("goa"), 2, 3, out, back, stay, 10000)
    fresh = budget.calculate(C.get("goa"), 2, 4, out, back, stay, 10000)
    thu = FEB10 + dt.timedelta(days=1)  # day 1 wrongly dated; day 2 is a Thursday
    plan = Itinerary(days=[{"day": 1, "date": thu, "title": "x", "activities": [], "meals": [], "tip": ""},
                           {"day": 2, "date": thu, "title": "y", "meals": [], "tip": "",
                            "activities": [{"time": "10:00", "title": "Anjuna Wednesday Flea Market",
                                            "details": ""}]}])
    issues = {i.code: i.fix for i in validate_plan(d, dt.date(2027, 1, 10), out, back, stay, stale, fresh,
                                                   False, plan)}
    assert issues == {"budget_stale": "auto", "over_budget": "ask", "itinerary_length": "auto",
                      "itinerary_dates": "auto", "closed_day": "auto"}
    missing = {i.code for i in validate_plan(d, dt.date(2027, 1, 10), None, None, None, None, None, False, None)}
    assert {"missing_transport", "missing_hotel", "missing_itinerary"} <= missing


@pytest.mark.parametrize(("text", "intent", "number"), [
    ("2", "select_option", 2), ("option 3", "select_option", 3), ("doosra wala", "select_option", 2),
    ("haan", "confirm", None), ("Book it", "confirm", None), ("nahi", "decline", None)])
def test_short_replies_need_no_model(text, intent, number):
    turn = quick_parse(text)
    assert turn.intent == intent and turn.option_number == number


def test_long_messages_go_to_the_model():
    assert quick_parse("Delhi to Goa next Friday for 3 people") is None
    assert quick_parse("train").mode == "train"


def test_retrieval_is_filtered_by_city(kb):
    hits = kb.search("agra", "Taj Mahal opening hours closed day", 3)
    assert hits and any("Taj Mahal" in h.text for h in hits)
    assert all("Agra" in h.text for h in hits)


async def test_no_passages_means_no_guessing():
    reply = await answer(None, "Who won the cricket world cup?", "Jaipur", [])
    assert "don't have information" in reply
