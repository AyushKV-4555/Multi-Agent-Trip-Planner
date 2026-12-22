# Multi-Agent Trip Planner

A multi-agent system that plans, books and manages a domestic trip in India from a plain-language
request, such as *"4 days in Goa from Lucknow in January, 2 people, under ₹40k, vegetarian, relaxed pace"*.
It handles the messy cases: no direct flight, sold-out dates, hill towns with no airport, monsoon
weather, budget trade-offs, and changes after booking.

> **Status: phase 3 of 7 complete.** The planner works end to end from the CLI: conversation,
> parallel search, optimisation, itinerary, validation, self-correction, grounded travel advice,
> approval, partial re-planning and memory. Conversations survive restarts. The API and UI come in phase 5.
> The original sequential prototype is kept in [`legacy/`](legacy/) for comparison.

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1. Foundation | Domain models, provider interfaces, synthetic inventory, pricing engine, weather, tests | ✅ |
| 2. Core planning | Intake (follow-up questions), supervisor, transport/stay agents, budget optimizer, validator + replan loop, itinerary | ✅ |
| 3. Grounding & conversation | RAG knowledge base (pgvector), checkpointer, human approval, partial re-planning, memory | ✅ |
| 4. Booking | Saga booking with undo, price drift, cancellation/refunds, disruption rebooking | |
| 5. API & UI | FastAPI + SSE streaming, React UI with map, timeline, budget, plan diffs | |
| 6. Quality | Guardrails, scenario tests, eval suite, Langfuse tracing, CI | |
| 7. Ship | Docker Compose for everything, demo | |

## Phase 3: grounding and conversation

**Knowledge base (RAG).** About 50 Wikivoyage guides: every destination, plus India-wide and
regional pages for rail travel, cuisine, Ladakh and Sikkim permits. They're fetched once into
`data/reference/guides.json` with revision ids, split into about 2,200 passages, embedded
locally (`BAAI/bge-small-en-v1.5` via ONNX, no API key) and stored in pgvector.

- **Hybrid retrieval** (`knowledge/retriever.py`). An HNSW vector search and a Postgres
  full-text search run side by side, and their rankings are merged with Reciprocal Rank Fusion.
  Embeddings catch paraphrases ("is it safe at night"); keywords catch exact names an embedding
  can blur ("Nathu La", "RAC").
- **Scoping.** Results come from the destination's guide, its region (the Ladakh page only for
  Leh) and India-wide pages, so Varanasi doesn't get Kerala's temple rules.
- **Grounding is enforced in code.** Only passages that pass a relevance check reach the model.
  Citations that point outside them are removed. An answer with no valid citation is replaced
  by "I'd rather not guess". If the model is down, the best passage is quoted with its source.
- **Where it's used.** Questions asked mid-conversation ("do we need a permit for Nathu La?")
  get cited answers. Every plan gets up to four local tips, generated in a sixth parallel
  branch, so they add no waiting time.

**Approval step.** After presenting a valid plan, the graph pauses with LangGraph's
`interrupt()`. The next message resumes the run: an approval saves the trip; a question gets an
answer and the plan stays pending; a change triggers a re-plan. Booking (phase 4) happens only
after approval.

**Partial re-planning** (`graph/changes.py`). A change re-runs only what it affects:

| Change | Searches re-run | Kept as is |
|---|---|---|
| "relaxed pace", new interests | none (itinerary only) | flights, hotel |
| "stay in the old city", "a cheaper hotel" | hotel | flights |
| "no flights", "faster journey" | transport | hotel |
| new start date | outbound, hotel, weather, tips | return |
| budget | none, but the optimizer may change anything | |

Relative requests ("cheaper", "better", "another hotel", "faster") become constraints against
the current plan. Each new version shows what changed, for example
*"Hotel: Mahua Comforts (3★) → Basera Guest House (2★) · Total: ₹68,900 → ₹61,690"*.

**Persistence and memory.**
- **Conversations** are checkpointed in Postgres (`langgraph-checkpoint-postgres`), so
  `--thread <id>` continues one after a restart.
- **Plans** are stored as versions under a trip id such as `TRP-5L5WD5` (`trips`, `trip_plans`).
- **Preferences** learned from approved trips (home city, diet, style, pace, modes to avoid)
  pre-fill the next trip and are mentioned in the plan. `forget-profile <user>` deletes them.

```bash
python -m app.cli index-guides                                   # once: embed the guides
python -m app.cli kb-search "permit for nathu la" --city gangtok
python -m app.cli --today 2026-12-22 chat --user me --trace      # plan, ask, change, approve
python -m app.cli --today 2026-12-22 chat --thread <id>          # resume after a restart
```

Two issues that only showed up in tests:
- LangGraph revives Pydantic models without validating them, so after a restart nested models
  came back as plain dicts. The in-memory saver never deserialises, which hid this.
  `graph/checkpoint.py` re-validates on load.
- On Windows, psycopg's async mode needs a selector event loop.

## Phase 2: the planner

```
            intake ──► respond                       (follow-up question, greeting, off-topic)
               │
               └──► prepare ─┬─► outbound ─┐
                             ├─► return ───┤
                             ├─► stay ─────┼─► optimize ─► itinerary ─► validate ─┬─► present
                             └─► weather ──┘                                      │
                                 ▲                                                ▼
                                 └───────────── (automatic fix) ──────────── replan ──► ask with options
```

The graph is in `backend/app/graph/planner.py` (LangGraph). Each user message is one run, and
conversation state lives in a checkpointer keyed by thread.

| Component | What it does | LLM? |
|---|---|---|
| Intake | Extracts the trip from free text over several turns, resolves typos and aliases ("jaipore", "Bombay"), fixes wrong years, rejects past or unsupported trips, and asks only for what's missing | Extraction only |
| Transport agent | Searches flights, trains and buses across gateway pairs in parallel. Adds taxi legs to towns without an airport or station. Scores comfort for the group (overnight bus with a senior, waitlist risk, night drives on hill roads) | No |
| Stay agent | Finds hotels near the city's main sights. Picks the room count and refundable rates by travel style | No |
| Optimizer | Searches every outbound × return × hotel combination for the best-value plan within budget. Adjusts the hotel when an overnight journey arrives a day later, or books the night before an arrival at 3 am | No |
| Itinerary builder | Schedules sights day by day, respecting opening hours, closed days (Taj Mahal on Friday), seasons (Rohtang, Pangong), pace, weather and travel time | No |
| Validator | Re-checks the finished plan against the raw facts and doesn't trust the builder. Errors trigger a re-plan; warnings are shown | No |
| Supervisor (replan) | Code lists the fixes that apply; the LLM picks the one that best suits the traveller. Bounded to 3 attempts. Anything the traveller would notice (dates, money, nights) becomes a question with pre-checked options | Picks the fix (falls back to code) |
| Presenter | The plan is rendered deterministically, so every price and time is exact. The LLM writes a short summary on top, which is dropped if it quotes a number that isn't in the plan | Summary only |

**Why this split.** The LLM handles language and judgment; code handles search, arithmetic and
rules. An LLM-built itinerary would happily put the Taj Mahal on a Friday. Here, every step
the LLM takes has a deterministic fallback, so the planner still produces a plan (without the
summary) if the model is down.

Example: *"Mumbai to Leh 5–9 Jan, 2 adults, budget ₹15,000"*. The planner tries cheaper hotels,
free sights and the cheapest combination, then explains that the cheapest workable plan costs
about ₹62,000. It offers to raise the budget, shorten the trip or switch to budget style, and
re-plans when the traveller replies with "1".

```bash
python -m app.cli --today 2026-12-22 chat --trace
python -m app.cli --today 2026-12-22 plan "Manali from Delhi 20-24 Jan, 2 adults, a kid and my elderly mother, no flights" --trace
```

`--trace` prints what each agent did on the turn (searches, optimizer result, validator verdict, each re-plan).

## Phase 1: what exists

```
backend/app/
  domain/      Typed Pydantic contracts: TripRequest, flights/trains/buses, hotels, weather, policies
  providers/   Interfaces (base.py) + mock/ (synthetic inventory) + real/ (Open-Meteo) + registry
  services/    pricing (demand model), geo (distances, city resolver), places, policies, clock
  data/        reference/ (hand-curated cities, climate normals), generator/ (seeded dataset), seed
  db/          SQLAlchemy models; migrations/ via Alembic
  agents/      intake, transport, stay, replanner (supervisor), presenter        (phase 2)
  graph/       LangGraph wiring + shared context                                  (phase 2)
  llm/         LLM port, Groq adapter, scripted fake for tests                    (phase 2)
  cli/         Developer CLI: seeding, every provider, and `chat` / `plan`
backend/tests/ unit/ (pure logic) + integration/ (providers and full conversations against a
               seeded test database, with a scripted LLM) + llm/ (opt-in live model checks)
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
| ~50 travel guides | Wikivoyage pages for every destination plus rail travel, cuisine and permit regions, about 2,200 passages (`data/reference/guides.json`). Text by Wikivoyage contributors, CC BY-SA 4.0 |
| 307 attractions | Real sights with opening hours, closed days, seasons, fees and durations (`data/reference/attractions.json`). Hand-compiled; check the details before relying on them |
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
python -m app.cli index-guides             # downloads the embedding model once (~130 MB)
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
pytest                          # all tests (LLM scripted, fully offline)
pytest tests/unit               # no database needed
RUN_LLM_TESTS=1 pytest tests/llm  # live checks against the real model (needs GROQ_API_KEY)
ruff check .
```
