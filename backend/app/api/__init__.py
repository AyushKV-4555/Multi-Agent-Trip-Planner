"""HTTP API.

    POST   /api/chat                     one input (text, card choice or form); streams progress (SSE)
    GET    /api/conversations/{id}       where a conversation stands (page refresh / restart)
    GET    /api/bookings?user_id=        the user's bookings
    GET    /api/bookings/{id}            one booking
    DELETE /api/bookings/{id}?user_id=   cancel (deletes the booking)
    GET    /api/users/{id}/preferences   remembered preferences
    GET    /api/cities                   supported destinations
    GET    /api/health
"""

import asyncio
import json
import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import BaseModel, Field

from app.graph.state import Deps
from app.services import bookings
from app.services.cities import get_cities

log = logging.getLogger(__name__)
ID = r"^[A-Za-z0-9_-]{1,64}$"

PROGRESS = {
    "collect_details": "Reading your message",
    "check_details": "Checking trip details",
    "choose_mode": "Comparing flights, trains and buses",
    "search_transport": "Searching journeys",
    "pick_transport": "Saving your journey",
    "search_hotels": "Finding hotels",
    "pick_hotel": "Saving your hotel",
    "calculate_budget": "Working out the budget",
    "optimise_budget": "Looking for a cheaper combination",
    "fetch_weather": "Checking the weather",
    "retrieve_knowledge": "Reading local travel guides",
    "write_itinerary": "Writing your day-by-day plan",
    "validate_plan": "Double-checking the plan",
    "correct_plan": "Fixing what the check found",
    "review": "Preparing your review",
    "save_booking": "Saving your booking",
}
STAGE_OF_KIND = {"details": "details", "mode": "transport", "transport": "transport", "hotel": "hotel",
                 "budget": "budget", "review": "review"}


@dataclass
class Services:
    graph: CompiledStateGraph
    deps: Deps
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)

    def lock(self, thread_id: str) -> asyncio.Lock:
        return self.locks.setdefault(thread_id, asyncio.Lock())


class TripForm(BaseModel):
    origin: str | None = Field(None, max_length=64)
    destination: str | None = Field(None, max_length=64)
    start_date: str | None = None
    end_date: str | None = None
    travellers: int | None = Field(None, ge=1, le=9)
    budget: int | None = Field(None, ge=0, le=10_000_000)
    mode: str | None = Field(None, pattern="^(flight|train|bus)$")
    interests: list[str] = Field(default_factory=list, max_length=10)
    preferences: list[str] = Field(default_factory=list, max_length=10)


class ChatRequest(BaseModel):
    user_id: str = Field(pattern=ID)
    thread_id: str | None = Field(None, pattern=ID)
    text: str | None = Field(None, min_length=1, max_length=2000)
    choice: dict[str, Any] | None = None
    form: TripForm | None = None


def _config(thread_id: str) -> dict:
    return {"configurable": {"thread_id": thread_id}, "recursion_limit": 60}


def _details_view(details: dict) -> dict:
    c = get_cities()
    view = dict(details)
    for key in ("origin", "destination"):
        city = c.get(details.get(key))
        view[f"{key}_name"] = city.name if city else None
    return view


async def snapshot(svc: Services, thread_id: str) -> dict | None:
    st = await svc.graph.aget_state(_config(thread_id))
    if not st.values:
        return None
    v = st.values
    pending = next((t.interrupts[0].value for t in st.tasks if t.interrupts), None)
    booking = v.get("booking")
    if booking and svc.deps.sessions and not await bookings.get_booking(svc.deps.sessions, booking["id"]):
        booking = {**booking, "status": "cancelled"}
    if pending:
        stage = STAGE_OF_KIND[pending["kind"]]
    elif booking:
        stage = "booked"
    else:
        stage = v.get("stage", "details")
    return {
        "thread_id": thread_id,
        "user_id": v.get("user_id"),
        "stage": stage,
        "pending": pending,
        "messages": v.get("messages", []),
        "details": _details_view(v.get("details") or {}),
        "outbound": v.get("outbound"),
        "inbound": v.get("inbound"),
        "hotel": v.get("hotel"),
        "budget": v.get("budget"),
        "weather": v.get("weather"),
        "itinerary": v.get("itinerary"),
        "knowledge": [{"section": k["section"], "source": k["source"]} for k in v.get("knowledge", [])],
        "issues": v.get("issues", []),
        "booking": booking,
    }


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def build_router(get: callable) -> APIRouter:
    """`get(request)` returns the Services for the running app."""
    router = APIRouter(prefix="/api")

    @router.post("/chat")
    async def chat(body: ChatRequest, request: Request) -> StreamingResponse:
        svc: Services = get(request)
        if not (body.text or body.choice or body.form):
            raise HTTPException(422, "Send text, a choice or the trip form.")
        thread_id = body.thread_id or uuid.uuid4().hex
        payload = ({"text": body.text} if body.text else {"choice": body.choice} if body.choice
                   else {"form": body.form.model_dump(exclude_none=True)})
        lock = svc.lock(thread_id)
        if lock.locked():
            raise HTTPException(409, "Still working on your previous message.")

        async def stream():
            async with lock:
                yield _sse("thread", {"thread_id": thread_id})
                config = _config(thread_id)
                st = await svc.graph.aget_state(config)
                if st.values and st.values.get("user_id") not in (None, body.user_id):
                    yield _sse("error", {"message": "This conversation belongs to someone else."})
                    return
                if any(t.interrupts for t in st.tasks):
                    graph_input: Any = Command(resume=payload)
                else:  # new conversation, or a finished one (a new message starts the next trip)
                    profile = (await bookings.get_preferences(svc.deps.sessions, body.user_id)
                               if svc.deps.sessions else {})
                    graph_input = {"inbox": payload, "user_id": body.user_id, "profile": profile}
                try:
                    async for update in svc.graph.astream(graph_input, config, context=svc.deps,
                                                          stream_mode="updates"):
                        for node in update:
                            if node in PROGRESS:
                                yield _sse("progress", {"node": node, "label": PROGRESS[node]})
                except Exception as e:  # keep the stream well-formed; state stays at the last checkpoint
                    log.exception("Turn failed")
                    yield _sse("error", {"message": f"Something went wrong ({type(e).__name__}). Please retry."})
                snap = await snapshot(svc, thread_id)
                if svc.deps.sessions and snap:
                    d = snap["details"]
                    title = (f"{d.get('origin_name') or '?'} → {d.get('destination_name')}"
                             if d.get("destination_name") else "New trip")
                    await bookings.save_conversation(svc.deps.sessions, thread_id, body.user_id, title, snap["stage"])
                yield _sse("state", snap)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.get("/conversations/{thread_id}")
    async def conversation(thread_id: str, request: Request, user_id: str = Query(pattern=ID)) -> dict:
        snap = await snapshot(get(request), thread_id)
        if not snap or snap["user_id"] != user_id:
            raise HTTPException(404, "Conversation not found.")
        return snap

    @router.get("/bookings")
    async def list_bookings(request: Request, user_id: str = Query(pattern=ID)) -> list[dict]:
        return await bookings.list_bookings(get(request).deps.sessions, user_id)

    @router.get("/bookings/{booking_id}")
    async def get_booking(booking_id: str, request: Request, user_id: str = Query(pattern=ID)) -> dict:
        b = await bookings.get_booking(get(request).deps.sessions, booking_id)
        if not b or b.get("user_id", user_id) != user_id:
            raise HTTPException(404, "Booking not found.")
        return b

    @router.delete("/bookings/{booking_id}")
    async def cancel_booking(booking_id: str, request: Request, user_id: str = Query(pattern=ID)) -> dict:
        conversation_id = await bookings.cancel_booking(get(request).deps.sessions, user_id, booking_id)
        if conversation_id is None:
            raise HTTPException(404, "Booking not found.")
        return {"cancelled": booking_id}

    @router.get("/users/{user_id}/preferences")
    async def preferences(user_id: str, request: Request) -> dict:
        if not user_id or len(user_id) > 64:
            raise HTTPException(422, "Bad user id.")
        prefs = await bookings.get_preferences(get(request).deps.sessions, user_id)
        city = get_cities().get(prefs.get("home_city"))
        return {**prefs, "home_city_name": city.name if city else None}

    @router.get("/cities")
    async def cities() -> list[dict]:
        return [{"id": c.id, "name": c.name, "state": c.state} for c in get_cities().all()]

    @router.get("/health")
    async def health(request: Request) -> dict:
        svc: Services = get(request)
        return {"status": "ok", "llm": svc.deps.model is not None, "knowledge_base": svc.deps.kb is not None}

    return router
