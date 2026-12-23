"""HTTP API for the planner: a chat endpoint that streams progress (SSE) plus read endpoints.

    POST /api/chat                          one message; streams `thread`, `progress`*, `result`
    GET  /api/threads/{id}                  where a conversation stands (page reload)
    GET  /api/threads/{id}/trip             bookings, payments and the audit trail
    POST /api/threads/{id}/disruptions      simulate a supplier event        (demo mode)
    GET|PUT /api/demo/faults                inject supplier/payment faults    (demo mode)
    GET  /api/health

Each turn runs in its own task that feeds a queue; the HTTP response only reads the queue. If
the browser goes away mid-turn, the turn still finishes and is checkpointed: a booking saga is
never cut off half-way by a closed tab. One turn per conversation at a time (409 otherwise).
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.api.ratelimit import RateLimiter
from app.api.views import TurnView, turn_view
from app.config import Settings, get_settings
from app.domain.booking import Disruption
from app.graph.planner import TripPlanner, TurnResult

log = logging.getLogger(__name__)

ID_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"
FRONTEND_DIST = Path(__file__).resolve().parents[3] / "frontend" / "dist"


@dataclass
class Runtime:
    planner: TripPlanner
    settings: Settings
    sessions: object
    locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    limiter: RateLimiter | None = None
    tasks: set[asyncio.Task] = field(default_factory=set)

    def lock(self, thread_id: str) -> asyncio.Lock:
        return self.locks.setdefault(thread_id, asyncio.Lock())

    @property
    def ctx(self):
        return self.planner.ctx


RuntimeFactory = Callable[[AsyncExitStack], Awaitable[Runtime]]


async def default_runtime(stack: AsyncExitStack) -> Runtime:
    """Production wiring: Postgres, the configured LLM, the Postgres checkpointer."""
    import datetime as dt

    import httpx

    from app.db.session import make_engine, make_sessionmaker
    from app.graph.checkpoint import open_checkpointer
    from app.graph.context import build_context
    from app.graph.planner import STATE_TYPES
    from app.services.clock import IST, FixedClock, SystemClock

    settings = get_settings()
    engine = make_engine()
    stack.push_async_callback(engine.dispose)
    sessions = make_sessionmaker(engine)
    http = await stack.enter_async_context(httpx.AsyncClient(timeout=settings.http_timeout_seconds))
    clock = (FixedClock(dt.datetime.combine(settings.app_today, dt.time(9, 0), tzinfo=IST))
             if settings.app_today else SystemClock())
    ctx = await build_context(settings, sessions, clock, http)
    saver = await stack.enter_async_context(open_checkpointer(settings, STATE_TYPES))
    return Runtime(planner=TripPlanner(ctx, saver), settings=settings, sessions=sessions)


# ----------------------------------------------------------------- schemas

class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    thread_id: str | None = Field(None, pattern=ID_PATTERN)
    user_id: str | None = Field(None, pattern=ID_PATTERN)
    choice: int | None = Field(None, ge=1, le=50, description="The option card clicked (1-based); "
                               "`message` is then only what the chat shows")


class CityView(BaseModel):
    id: str
    name: str
    state: str


class FaultRules(BaseModel):
    rules: dict[str, str] = Field(default_factory=dict, description='e.g. {"payment": "declined"}')


class BookingView(BaseModel):
    component: str
    description: str
    pnr: str | None
    ticket_status: str | None
    amount: int
    status: str
    refunded: int


class PaymentView(BaseModel):
    id: str
    amount: int
    refunded: int
    status: str


class EventView(BaseModel):
    at: str
    type: str
    detail: dict


class TripView(BaseModel):
    trip_id: str
    status: str
    version: int
    bookings: list[BookingView]
    payments: list[PaymentView]
    events: list[EventView]


def _sse(event: str, data: BaseModel | dict) -> bytes:
    body = data.model_dump_json() if isinstance(data, BaseModel) else json.dumps(data)
    return f"event: {event}\ndata: {body}\n\n".encode()


# --------------------------------------------------------------------- app

def create_app(runtime_factory: RuntimeFactory = default_runtime) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        async with AsyncExitStack() as stack:
            app.state.rt = await runtime_factory(stack)
            if app.state.rt.limiter is None:
                app.state.rt.limiter = RateLimiter(app.state.rt.settings.rate_limit_per_minute)
            yield
            for t in list(app.state.rt.tasks):  # let running turns finish (bounded)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(asyncio.shield(t), timeout=30)

    settings = get_settings()
    app = FastAPI(title="Trip Planner API", version="0.5.0", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins,
                       allow_methods=["GET", "POST", "PUT"], allow_headers=["Content-Type"])

    def rt(request: Request) -> Runtime:
        return request.app.state.rt

    def limit(r: Runtime, request: Request) -> None:
        wait = r.limiter.check(request.client.host if request.client else "unknown")
        if wait is not None:
            raise HTTPException(429, "Too many messages; please slow down.",
                                headers={"Retry-After": str(max(1, int(wait + 0.5)))})

    def demo_only(r: Runtime) -> None:
        if not r.settings.demo_mode:
            raise HTTPException(404, "Not found")

    @app.get("/api/health")
    async def health(request: Request) -> dict:
        r = rt(request)
        db = True
        try:
            async with r.sessions() as s:
                await s.execute(text("select 1"))
        except Exception:
            db = False
        return {"status": "ok" if db else "degraded", "database": db,
                "llm": r.settings.llm_provider, "demo_mode": r.settings.demo_mode}

    @app.get("/api/cities", response_model=list[CityView])
    async def cities(request: Request) -> list[CityView]:
        """Every city the planner knows, for the search form's suggestions."""
        places = rt(request).planner.ctx.providers.places
        return sorted((CityView(id=c.id, name=c.name, state=c.state) for c in places.cities.values()),
                      key=lambda c: c.name)

    @app.post("/api/chat")
    async def chat(body: ChatRequest, request: Request) -> StreamingResponse:
        import uuid
        r = rt(request)
        limit(r, request)
        thread_id = body.thread_id or uuid.uuid4().hex
        lock = r.lock(thread_id)
        if lock.locked():
            raise HTTPException(409, "Still working on the previous message for this conversation.")
        await lock.acquire()
        queue: asyncio.Queue[bytes | None] = asyncio.Queue()

        async def run() -> None:
            try:
                await queue.put(_sse("thread", {"thread_id": thread_id}))
                async for item in r.planner.chat_stream(body.message, thread_id, body.user_id,
                                                      choice=body.choice):
                    if isinstance(item, TurnResult):
                        await queue.put(_sse("result", turn_view(item, r.ctx)))
                    else:
                        await queue.put(_sse("progress", item))
            except Exception:
                log.exception("turn failed (thread %s)", thread_id)
                await queue.put(_sse("error", {"message": "Something went wrong on my side. "
                                                          "Please try again."}))
            finally:
                lock.release()
                await queue.put(None)

        task = asyncio.create_task(run())
        r.tasks.add(task)
        task.add_done_callback(r.tasks.discard)

        async def stream() -> AsyncIterator[bytes]:
            while (chunk := await queue.get()) is not None:
                yield chunk

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.get("/api/threads/{thread_id}", response_model=TurnView)
    async def thread_state(thread_id: str, request: Request) -> TurnView:
        r = rt(request)
        _check_id(thread_id)
        result = await r.planner.state(thread_id)
        if result is None:
            raise HTTPException(404, "Unknown conversation")
        return turn_view(result, r.ctx)

    @app.get("/api/threads/{thread_id}/trip", response_model=TripView)
    async def trip(thread_id: str, request: Request) -> TripView:
        r = rt(request)
        _check_id(thread_id)
        return await _trip_view(r, thread_id)

    @app.post("/api/threads/{thread_id}/disruptions", response_model=TurnView)
    async def disrupt(thread_id: str, event: Disruption, request: Request) -> TurnView:
        r = rt(request)
        demo_only(r)
        limit(r, request)
        _check_id(thread_id)
        lock = r.lock(thread_id)
        if lock.locked():
            raise HTTPException(409, "Still working on the previous message for this conversation.")
        async with lock:
            if await r.planner.state(thread_id) is None:
                raise HTTPException(404, "Unknown conversation")
            return turn_view(await r.planner.notify(thread_id, event), r.ctx)

    @app.get("/api/demo/faults", response_model=FaultRules)
    async def get_faults(request: Request) -> FaultRules:
        r = rt(request)
        demo_only(r)
        return FaultRules(rules=dict(r.ctx.faults.rules))

    @app.put("/api/demo/faults", response_model=FaultRules)
    async def set_faults(body: FaultRules, request: Request) -> FaultRules:
        r = rt(request)
        demo_only(r)
        allowed = ("price:", "requote:", "hold:", "confirm:", "payment", "cancel")
        bad = [k for k in body.rules if not k.startswith(allowed)]
        if bad:
            raise HTTPException(422, f"Unknown fault rule(s): {', '.join(bad)}")
        r.ctx.faults.rules.clear()
        r.ctx.faults.rules.update(body.rules)
        return FaultRules(rules=dict(r.ctx.faults.rules))

    if FRONTEND_DIST.is_dir():  # built UI, served from the same origin (phase 7 image)
        app.mount("/", StaticFiles(directory=FRONTEND_DIST, html=True), name="ui")
    return app


def _check_id(thread_id: str) -> None:
    import re
    if not re.match(ID_PATTERN, thread_id):
        raise HTTPException(422, "Invalid conversation id")


async def _trip_view(r: Runtime, thread_id: str) -> TripView:
    from sqlalchemy import select

    from app.db import models as m

    trip = await r.ctx.trips.by_thread(thread_id)
    if trip is None:
        raise HTTPException(404, "No trip on this conversation yet")
    async with r.sessions() as s:
        rows = list(await s.scalars(select(m.BookingRow).where(m.BookingRow.trip_id == trip.id)
                                    .order_by(m.BookingRow.id)))
        events = list(await s.scalars(select(m.BookingEventRow)
                                      .where(m.BookingEventRow.trip_id == trip.id)
                                      .order_by(m.BookingEventRow.id)))
    payments = await r.ctx.booking.repo.payment_for(trip.id)
    return TripView(
        trip_id=trip.id, status=trip.status, version=trip.current_version,
        bookings=[BookingView(component=b.component, description=b.description, pnr=b.pnr,
                              ticket_status=b.ticket_status, amount=b.amount, status=b.status,
                              refunded=b.refunded) for b in rows
                  if b.status in ("confirmed", "cancelled")],
        payments=[PaymentView(id=p.id, amount=p.amount, refunded=p.refunded, status=p.status)
                  for p in payments],
        events=[EventView(at=e.at.isoformat(), type=e.type, detail=e.detail) for e in events])

