"""End-to-end conversation flows through the API (scripted LLM, real graph, real database)."""

from tests.conftest import TRIP, itinerary_for


async def to_hotels(client, mode: str = "train", **trip) -> dict:
    state = await client.form(**({**TRIP, "budget": 60000} | trip))
    assert state["pending"]["kind"] == "mode"
    state = await client.choose(mode=mode)
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])  # outbound
    state = await client.choose(option_id=state["pending"]["options"][-1]["id"])  # return
    assert state["pending"]["kind"] == "hotel"
    return state


async def to_review(client, model, **trip) -> dict:
    state = await to_hotels(client, **trip)
    model.add("Itinerary", itinerary_for(TRIP["start_date"], 5))
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    assert state["pending"]["kind"] == "review", state["pending"]
    return state


# 1. Natural-language details (English + Hinglish) are extracted into the trip.
async def test_natural_language_details_are_extracted(client, model):
    model.add("UserTurn", {"intent": "trip_details", "origin": "Bombay", "destination": "Goa",
                           "start_date": "2027-02-10", "end_date": "2027-02-14", "travellers": 2, "budget": 60000,
                           "interests": ["beaches", "food"]})
    state = await client.text("Bombay se Goa jana hai 10 se 14 Feb, hum 2 log, budget 60k, beaches aur food pasand")

    d = state["details"]
    assert (d["origin"], d["destination"], d["travellers"], d["budget"]) == ("mumbai", "goa", 2, 60000)
    assert d["interests"] == ["beaches", "food"]
    assert state["pending"]["kind"] == "mode"  # nothing missing: straight to the travel mode
    prompt = model.calls("UserTurn")[0]
    assert "Today is 2027-01-10" in prompt and "hum 2 log" in prompt


# 2. Only missing details are asked for, and an answered question is never repeated.
async def test_asks_only_for_missing_details_once(client, model):
    model.add("UserTurn", {"intent": "trip_details", "destination": "Goa"})
    state = await client.text("I want to go to Goa")
    question = state["pending"]["message"]
    assert state["pending"]["kind"] == "details"
    assert "starting from" in question and "dates" in question and "how many" in question
    assert "budget" in question and "where you'd like to go" not in question

    model.add("UserTurn", {"intent": "trip_details", "origin": "Mumbai", "start_date": "2027-02-10",
                           "nights": 4})
    state = await client.text("From Mumbai, 10 Feb for 4 nights")
    question = state["pending"]["message"]
    assert state["details"]["end_date"] == "2027-02-14"
    assert "how many people" in question and "budget" not in question  # budget was asked once already

    model.add("UserTurn", {"intent": "trip_details", "travellers": 3})
    state = await client.text("3 of us")
    assert state["pending"]["kind"] == "mode" and state["details"]["budget"] is None


# 3 + 4. Transport: mode, then outbound and return journeys; the selections are saved in state.
async def test_transport_selection_is_saved(client, model):
    state = await client.form(**TRIP, budget=60000)
    cards = {c["mode"]: c for c in state["pending"]["cards"]}
    assert all(cards[m]["available"] for m in ("flight", "train", "bus"))

    state = await client.choose(mode="flight")
    assert state["pending"]["kind"] == "transport" and state["pending"]["direction"] == "outbound"
    outbound = state["pending"]["options"][1]
    assert {"price", "depart", "arrive", "duration_min"} <= outbound.keys()

    state = await client.choose(option_id=outbound["id"])
    assert state["outbound"] == outbound
    assert state["pending"]["direction"] == "return"

    second_return = state["pending"]["options"][1]
    state = await client.text("2")  # a typed pick works too, with no model call
    assert state["inbound"] == second_return and state["outbound"] == outbound
    assert state["details"]["mode"] == "flight" and state["pending"]["kind"] == "hotel"
    assert not model.calls("UserTurn")


# 5. Hotel selection is saved, with rooms worked out for the group.
async def test_hotel_selection_is_saved(client, model):
    state = await to_hotels(client, travellers=4)
    hotel = state["pending"]["options"][2]
    assert {"name", "price_per_night", "rating", "area", "rooms"} <= hotel.keys()
    model.add("Itinerary", itinerary_for(TRIP["start_date"], 5))
    state = await client.choose(option_id=hotel["id"])
    assert state["hotel"]["id"] == hotel["id"]
    assert state["hotel"]["rooms"] * state["hotel"]["max_guests"] >= 4


# 6. The budget adds up: fares x travellers, room nights, food and local transport.
async def test_budget_is_calculated(client, model):
    state = await to_review(client, model)
    b, out, back, hotel = state["budget"], state["outbound"], state["inbound"], state["hotel"]
    assert b["transport"] == (out["price"] + back["price"]) * 2
    assert b["hotel"] == hotel["price_per_night"] * hotel["rooms"] * 4
    assert b["total"] == b["transport"] + b["hotel"] + b["food"] + b["local_transport"]
    assert b["food"] > 0 and b["local_transport"] > 0 and b["over_by"] == 0


# 7. Over budget: a cheaper combination is offered and can be accepted.
async def test_cheaper_alternative_is_offered_and_applied(client, model):
    state = await client.form(**TRIP, budget=30000)
    state = await client.choose(mode="flight")
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    priciest = max(state["pending"]["options"], key=lambda h: h["price_per_night"] * h["rooms"])
    state = await client.choose(option_id=priciest["id"])

    pending = state["pending"]
    assert pending["kind"] == "budget" and pending["budget"]["over_by"] > 0
    offer = pending["suggestion"]
    assert offer and offer["budget"]["total"] <= 30000 and offer["changes"]

    model.add("Itinerary", itinerary_for(TRIP["start_date"], 5))
    state = await client.choose(action="accept")
    assert state["pending"]["kind"] == "review"
    assert state["budget"]["over_by"] == 0 and state["budget"]["total"] == offer["budget"]["total"]
    assert state["hotel"]["id"] == offer["hotel"]["id"]


async def test_impossible_budget_explains_gap_and_can_be_raised(client, model):
    state = await client.form(**TRIP, budget=5000)
    state = await client.choose(mode="flight")
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    pending = state["pending"]
    assert pending["kind"] == "budget" and pending["suggestion"] is None
    assert "cheapest options cost" in pending["message"] and pending["lowest"] > 5000

    model.add("Itinerary", itinerary_for(TRIP["start_date"], 5))
    state = await client.choose(action="increase", amount=pending["budget"]["total"])
    assert state["details"]["budget"] == pending["budget"]["total"]
    assert state["pending"]["kind"] == "review"


# 8 + 10. Weather and local knowledge feed the itinerary, which covers every day.
async def test_itinerary_uses_weather_and_local_knowledge(client, model):
    state = await to_review(client, model, interests=["beaches", "food"])
    assert state["weather"]["available"] and len(state["weather"]["days"]) == 5
    assert len(state["itinerary"]["days"]) == 5
    assert state["knowledge"]  # guide passages were retrieved

    prompt = model.calls("Itinerary")[0]
    assert "Exactly 5 days" in prompt and "beaches, food" in prompt
    assert "rain chance" in prompt  # weather by day
    assert "Basilica of Bom Jesus" in prompt  # curated sights with hours
    assert "Goa —" in prompt  # retrieved guide passages
    assert "fetch_weather" in client.progress and "retrieve_knowledge" in client.progress


# 9. Questions are answered from the guides, and admitted when the guides don't cover them.
async def test_questions_are_grounded_in_the_guides(client, model):
    state = await to_hotels(client)
    model.add("UserTurn", {"intent": "question", "question": "What local food should I try in Goa?"})
    model.say("Try fish curry rice and bebinca.")
    state = await client.text("goa mein kya khana try karu?")
    answer = state["messages"][-1]["content"]
    assert "fish curry" in answer and "Sources:" in answer
    assert state["pending"]["kind"] == "hotel"  # back to the same choice
    assert "Goa —" in model.calls("text")[0]  # the model saw the retrieved Goa passages

    model.add("UserTurn", {"intent": "question", "question": "What is the Tesla share price?"})
    state = await client.text("tesla share price?")
    assert "don't have information" in state["messages"][-1]["content"]
    assert len(model.calls("text")) == 1  # no model call without supporting passages


# 11. Self-correction: a flawed itinerary is caught by validation and rewritten with feedback.
async def test_plan_is_self_corrected(client, model):
    state = await to_hotels(client)
    model.add("Itinerary", itinerary_for(TRIP["start_date"], 3, sight="Anjuna Wednesday Flea Market"))
    model.add("Itinerary", itinerary_for(TRIP["start_date"], 5))
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])

    assert state["pending"]["kind"] == "review" and not state["issues"]
    assert len(state["itinerary"]["days"]) == 5
    first, second = model.calls("Itinerary")
    assert "previous draft had problems" not in first
    assert "3 day(s) but the trip has 5" in second and "closed on Thu" in second
    assert any("Self-check" in m["content"] for m in state["messages"])


async def test_correction_gives_up_after_the_limit(client, model):
    state = await to_hotels(client)
    for _ in range(3):  # keeps producing the wrong length
        model.add("Itinerary", itinerary_for(TRIP["start_date"], 2))
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    assert state["pending"]["kind"] == "review"
    assert state["pending"]["warnings"]  # tells the traveller instead of looping forever
    assert len(model.calls("Itinerary")) == 3  # first draft + 2 corrections


# 12 + 13 + 14. Booking saves a record; it is listed; cancelling deletes it.
async def test_booking_listing_and_cancellation(client, model):
    await to_review(client, model)
    state = await client.choose(action="confirm")
    booking = state["booking"]
    assert state["stage"] == "booked" and booking["id"].startswith("TRP-")
    assert booking["total"] == state["budget"]["total"]

    listed = (await client.http.get("/api/bookings", params={"user_id": client.user_id})).json()
    assert [b["id"] for b in listed] == [booking["id"]]
    assert listed[0]["plan"]["hotel"]["id"] == state["hotel"]["id"]
    assert listed[0]["plan"]["itinerary"]["days"]

    prefs = (await client.http.get(f"/api/users/{client.user_id}/preferences")).json()
    assert prefs["home_city"] == "mumbai" and prefs["preferred_mode"] == "train"

    other = await client.http.delete(f"/api/bookings/{booking['id']}", params={"user_id": "someone-else"})
    assert other.status_code == 404
    resp = await client.http.delete(f"/api/bookings/{booking['id']}", params={"user_id": client.user_id})
    assert resp.status_code == 200
    assert (await client.http.get("/api/bookings", params={"user_id": client.user_id})).json() == []
    snap = (await client.http.get(f"/api/conversations/{client.thread_id}",
                                  params={"user_id": client.user_id})).json()
    assert snap["booking"]["status"] == "cancelled"


async def test_preferences_prefill_the_next_trip(client, model):
    await to_review(client, model)
    await client.choose(action="confirm")
    client.thread_id = None  # "Plan another trip"
    model.add("UserTurn", {"intent": "trip_details", "destination": "Jaipur", "start_date": "2027-03-05",
                           "end_date": "2027-03-08", "travellers": 2, "no_budget": True})
    state = await client.text("Jaipur 5 to 8 March, 2 people, no fixed budget")
    assert state["details"]["origin"] == "mumbai"  # home city remembered
    assert any("home city" in m["content"] for m in state["messages"])
    assert state["pending"]["preferred"] == "train"


async def test_changing_dates_resets_dependent_choices(client, model):
    state = await to_hotels(client)
    model.add("UserTurn", {"intent": "trip_details", "start_date": "2027-02-12"})
    state = await client.text("actually make it from 12 Feb")
    assert state["details"]["end_date"] == "2027-02-16"  # trip length kept
    assert state["outbound"] is None and state["pending"]["kind"] == "transport"
