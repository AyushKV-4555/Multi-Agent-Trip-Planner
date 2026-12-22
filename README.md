# Multi-Agent Trip Planner

A multi-agent system that plans, books and manages a domestic trip in India from a plain-language
request, such as *"4 days in Goa from Lucknow in January, 2 people, under ₹40k, vegetarian, relaxed pace"*.
It handles the messy cases: no direct flight, sold-out dates, hill towns with no airport, monsoon
weather, budget trade-offs, and changes after booking.

> **Status: phase 1 of 7 complete.** Phase 1 covers the data and provider foundation. The agents come in phase 2.
> The original sequential prototype is kept in [`legacy/`](legacy/) for comparison.

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1. Foundation | Domain models, provider interfaces, synthetic inventory, pricing engine, weather, tests | ✅ |
| 2. Core planning | Intake (follow-up questions), supervisor, transport/stay agents, budget optimizer, validator + replan loop, itinerary | ⏳ |
| 3. Grounding & conversation | RAG knowledge base (pgvector), checkpointer, human approval, partial re-planning, memory | |
| 4. Booking | Saga booking with undo, price drift, cancellation/refunds, disruption rebooking | |
| 5. API & UI | FastAPI + SSE streaming, React UI with map, timeline, budget, plan diffs | |
| 6. Quality | Guardrails, scenario tests, eval suite, Langfuse tracing, CI | |
| 7. Ship | Docker Compose for everything, demo | |

## Phase 1: what exists

```
backend/app/
  domain/      Typed Pydantic contracts: TripRequest, flights/trains/buses, hotels, weather, policies
  providers/   Interfaces (base.py) + mock/ (synthetic inventory) + real/ (Open-Meteo) + registry
  services/    pricing (demand model), geo (distances, city resolver), places, policies, clock
  data/        reference/ (hand-curated cities, climate normals), generator/ (seeded dataset), seed
  db/          SQLAlchemy models; migrations/ via Alembic
  cli/         Developer CLI for seeding and trying every provider
backend/tests/ unit/ (pure logic) + integration/ (providers against a seeded test database)
```

### Design decisions

**Mock data behind real interfaces.** Agents depend on `FlightProvider`, `HotelProvider` and the other
interfaces, never on an implementation. Every provider today is `mock`, backed by a generated dataset.
To go live you write e.g. a `CleartripFlightProvider` that returns the same domain types, register it
in `providers/registry.py`, and set `FLIGHT_PROVIDER=cleartrip`. Weather is already real (Open-Meteo).

**Schedules plus a pricing engine, not a static price list.** The database stores *schedules* and *inventory*
(what runs on which weekdays, seats, rooms). Price and availability for a given date come from
`services/pricing.py`, a deterministic revenue-management model:

```
demand     = season(destination, month) × festival × weekend × popularity × noise
final load = how full the flight/train/hotel ends up on the day
booked now = final load × booking curve(days before departure)
price      = base × demand × advance-purchase × scarcity
```

So prices rise towards departure, New Year in Goa sells out, Leh is cheap in winter, and trains
show `WAITLIST` in peak weeks. The "noise" is a stable hash, not `random`. **The same query with the
same pinned "today" always returns the same answer**, which is what makes the evals reproducible.

**Seeded, fingerprinted dataset.** `DATA_SEED=42` always produces identical data, and the dataset's
content hash is stored in `dataset_meta`. Evals can then prove two runs used the same data.

**Results carry notes.** Every search returns `SearchResult(items, sold_out, notes)`. An empty list with
*"Direct flights on this route are seasonal (operate: Oct–Mar)"* tells an agent to change mode;
*"3 options sold out"* tells it to try another date. Agents explain and recover instead of just failing.

**Graceful degradation.** Weather uses the live forecast for the first 16 days and 5-year climate
averages after that, or whenever the API is down. Weather is advisory, so it never fails a plan.

### The synthetic world

| | |
|---|---|
| 44 cities | Metros, heritage and beach destinations, and hill towns. Aliases and renames resolve (Bangalore, Bombay, Sri Vijaya Puram→Port Blair) |
| 138 areas | Real neighbourhoods with tags (`beach`, `old_city`, `near_station`, `houseboat`…) for "stay near X" |
| 36 airports, ~1,090 flights | 5 fictional airlines (budget and full-service), hubs, one-stop and self-transfer connections, seasonal airports (Jaisalmer only Oct–Mar) |
| 38 stations, ~960 trains | Rajdhani, Shatabdi, Vande Bharat, Superfast, toy trains. Classes SL/3A/2A/1A/CC/EC, RAC/waitlist, 60-day booking window |
| ~650 bus routes | Regional operators. Every road-only hill town is connected, and the Leh highways are seasonal |
| ~550 hotels, ~1,490 room types | Fictional names. Hostels to 5★, resorts, heritage havelis, houseboats, desert camps. Refundable and non-refundable rates |
| Climate normals | 5-year monthly averages per city from Open-Meteo history (`data/reference/climate_normals.json`) |

Towns without an airport or railway (Manali, Rishikesh, Darjeeling, Ooty, Munnar, Coorg…) are reached
through computed **gateways**: the nearest airports and stations, with road distance and drive time.

*Caveats:* coordinates are approximate, and the climate model runs warm in Himalayan valleys
(it shows Manali's January low as about 3°C; the real figure is around −2°C).

## Running it

Prerequisites: Python 3.12+, Docker.

```bash
docker compose up -d                       # Postgres 17 + pgvector on localhost:5433
cp .env.example .env                       # then fill in keys

cd backend
python -m venv .venv && .venv/Scripts/activate   # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
python -m app.cli seed
```

Try the providers (add `--today YYYY-MM-DD` to pin the date that prices depend on):

```bash
python -m app.cli resolve "banglore"
python -m app.cli gateways manali
python -m app.cli flights DEL GOI 2027-01-15 -p 2
python -m app.cli trains NDLS MAO 2026-12-28          # peak week: waitlists
python -m app.cli buses manali leh 2027-01-15          # highway closed in winter
python -m app.cli hotels goa 2027-01-15 2027-01-18 --tags beach --max 6000
python -m app.cli weather goa 2027-01-04 2027-01-09    # forecast, then climate averages
```

Tests (integration tests create and seed a separate `tripplanner_test` database):

```bash
pytest            # all tests
pytest tests/unit # no database needed
ruff check .
```
