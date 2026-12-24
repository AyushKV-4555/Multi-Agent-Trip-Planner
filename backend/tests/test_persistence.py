"""15. A conversation survives a page refresh and a backend restart (Postgres checkpointer)."""

import httpx

from app.api import Services
from app.database import psycopg_url
from app.graph.state import Deps
from app.graph.workflow import build_graph, postgres_checkpointer
from app.main import create_app
from tests.conftest import TODAY, TRIP, Client, itinerary_for


async def test_conversation_survives_a_backend_restart(db_url, model, kb, sessions, settings):
    deps = Deps(settings=settings, model=model, kb=kb, sessions=sessions, today=lambda: TODAY)

    async def start() -> tuple:
        cm = postgres_checkpointer(psycopg_url(db_url))
        saver = await cm.__aenter__()
        app = create_app(services=Services(graph=build_graph(saver), deps=deps), settings=settings)
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        return cm, http

    # First "server": plan up to the hotel choice.
    cm, http = await start()
    client = Client(http, "u-restart")
    await client.form(**TRIP, budget=60000)
    state = await client.choose(mode="train")
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    state = await client.choose(option_id=state["pending"]["options"][0]["id"])
    assert state["pending"]["kind"] == "hotel"
    thread_id, chosen = client.thread_id, (state["outbound"], state["inbound"])
    await http.aclose()
    await cm.__aexit__(None, None, None)  # the process goes away: pool closed, nothing in memory

    # Second "server": a fresh graph and connection pool over the same database.
    cm, http = await start()
    try:
        snap = (await http.get(f"/api/conversations/{thread_id}", params={"user_id": "u-restart"})).json()
        assert snap["pending"]["kind"] == "hotel"  # what the refreshed page shows
        assert (snap["outbound"], snap["inbound"]) == chosen
        assert snap["details"]["destination"] == "goa" and len(snap["messages"]) > 4

        other = await http.get(f"/api/conversations/{thread_id}", params={"user_id": "someone-else"})
        assert other.status_code == 404

        client = Client(http, "u-restart")
        client.thread_id = thread_id
        model.add("Itinerary", itinerary_for(TRIP["start_date"], 5))
        state = await client.choose(option_id=snap["pending"]["options"][0]["id"])  # resume where we left off
        assert state["pending"]["kind"] == "review" and state["outbound"] == chosen[0]
    finally:
        await http.aclose()
        await cm.__aexit__(None, None, None)
