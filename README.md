# Multi-Agent Trip Planner

A multi-agent system that plans, books and manages a domestic trip in India from a plain-language
request, such as *"4 days in Goa from Lucknow in January, 2 people, under ₹40k, vegetarian, relaxed pace"*.
It handles the messy cases: no direct flight, sold-out dates, hill towns with no airport, monsoon
weather, budget trade-offs, and changes after booking.

> **Status: complete (7 of 7 phases).** A web app (FastAPI + React) and a CLI over the same
> planner: conversation, parallel search, optimisation, itinerary, validation, self-correction,
> grounded travel advice, approval, partial re-planning and memory, then booking with rollback,
> cancellations with policy refunds, and rebooking after disruptions. Guardrails, four eval
> suites gating CI, optional Langfuse tracing, and one-command Docker deployment.
> The original sequential prototype is kept in [`legacy/`](legacy/) for comparison.

**You choose each step.** Like a booking site, the app asks before it decides. After the trip
details, it asks *"Let me choose each step"* or *"Plan everything for me"*. Step by step:
- **Travel mode.** Flight, train or bus, each with its real "from ₹" price and fastest time.
  A mode with nothing that day shows why, plus the nearest dates that have it.
- **Class.** Saver or Flexi fares with their cancellation rules; SL, 3A, 2A, 1A, CC or EC with
  seat availability; or the bus type.
- **Journey.** Cards with times, duration, AVL/RAC/WL availability, the policy, and the price
  as a share of the budget. They can be sorted by recommended, cheapest or fastest, with more on
  demand.
- **Return.** Defaults to the same mode and class, and only shows journeys that leave after
  the traveller arrives.

The picks are locked: the hotel, itinerary and replanner work around them. Card clicks are sent
as structured choices, so choosing costs no model calls. A mode or class the traveller already
named (*"by train"*, *"3A"*) is used without asking, and the reply says so.

## Quick start

```bash
cp .env.example .env            # add GROQ_API_KEY (free at console.groq.com)
docker compose up --build       # → http://localhost:8000
```

The first start migrates the database, generates the dataset and indexes the travel guides
(about 2 minutes). Later starts reuse them. [What it can do](docs/CAPABILITIES.md) lists every
situation it handles, a [demo script](docs/DEMO.md) walks through every feature in 10 minutes,
and the [eval report](docs/EVALS.md) shows how well it works.

## Architecture

```mermaid
flowchart LR
    UI["React UI<br/>search · choice cards · itinerary · map · budget · bookings"] -- "SSE /api/chat" --> API
    subgraph API["FastAPI"]
        G["guardrails<br/>PII redaction · injection refusal"] --> RL["rate limit ·<br/>one turn per thread"]
    end
    API --> P
    subgraph P["LangGraph planner (checkpointed per conversation)"]
        I[intake] --> CH["choose (guided)<br/>mode · class · journey"] --> S
        I --> S["parallel search<br/>transport · stay · weather · tips"] --> O[optimise] --> IT[itinerary] --> V[validate]
        V -- errors --> R["replan<br/>(supervisor)"] --> S
        V -- ok --> A["approval<br/>interrupt()"] --> B["book (saga)"]
        B --> C["cancel · disruptions · rebook"]
    end
    P -- "extraction, judgement, summary" --> LLM["Groq<br/>gpt-oss-120b / 20b"]
    P --> PR["providers<br/>flights · trains · buses · hotels<br/>(mock, behind real interfaces)"]
    P --> KB["knowledge base<br/>pgvector + full-text, RRF"]
    P --> DB[("Postgres<br/>checkpoints · trips · bookings · payments")]
    P -. optional .-> LF[Langfuse traces]
```

## Roadmap

| Phase | Scope | Status |
|---|---|---|
| 1. Foundation | Domain models, provider interfaces, synthetic inventory, pricing engine, weather, tests | ✅ |
| 2. Core planning | Intake (follow-up questions), supervisor, transport/stay agents, budget optimizer, validator + replan loop, itinerary | ✅ |
| 3. Grounding & conversation | RAG knowledge base (pgvector), checkpointer, human approval, partial re-planning, memory | ✅ |
| 4. Booking | Saga booking with undo, price drift, cancellation/refunds, disruption rebooking | ✅ |
| 5. API & UI | FastAPI + SSE streaming, React UI with map, timeline, budget, plan diffs | ✅ |
| 6. Quality | Guardrails, scenario tests, eval suite, Langfuse tracing, CI | ✅ |
| 7. Ship | Docker Compose for everything, demo | ✅ |

## Phase 7: shipping

- **One image** (`Dockerfile`, multi-stage). Node builds the React UI. A slim Python 3.12 image
  runs the API and serves the UI on the same origin. The embedding model is baked in, so
  start-up needs no downloads and the app runs as a non-root user with a health check.
- **One command** (`docker-compose.yml`): Postgres with pgvector, plus the app, started once the
  database is healthy. The entrypoint is idempotent. It runs migrations, seeds only an empty
  database (`seed --if-empty`), and re-indexes the guides only when they changed. A restart
  keeps conversations, bookings and the index.
- **Configuration** comes from `.env`. Empty values count as unset, so `APP_TODAY=` and unset
  compose variables don't break start-up. That bug was found while containerising.
- **Verified cold.** A fresh database through the image's entrypoint: migrate, seed (same
  dataset fingerprint as development), index 2,178 passages, then every eval suite on Linux,
  all passing.
- **Browser smoke test** (`e2e/ui_smoke.py`, Playwright) against the running container: plan,
  usage line, injection refusal, PII redaction with a grounded answer, booking, reload, and no
  console errors.
- [`docs/DEMO.md`](docs/DEMO.md) is a 10-minute interview walkthrough, with the point each step
  makes and answers to likely questions.

## Phase 6: quality

**Guardrails** (`app/guardrails/`) run before the graph. LangGraph checkpoints a turn's input
before the first node runs, so screening any later would be too late to keep data out of
storage.
- **Personal data is redacted**: card numbers (Luhn-checked), Aadhaar, phone numbers, PAN, UPI
  ids and emails. The traveller is told what was removed, and none of it reaches the model, the
  database or traces.
- **Prompt injection** ("ignore previous instructions…") is refused without a model call, and
  the conversation is left untouched.
- **Replies are scrubbed** of anything shaped like an API key.
- **Rate limiting**: per-client sliding windows on chat and simulated events (429 with
  `Retry-After`), on top of one turn per conversation at a time.

**Evals** (`app/evals/`, details in [`docs/EVALS.md`](docs/EVALS.md)). Four suites, gating CI:

| Suite | Measures | Result |
|---|---|---|
| planner (offline) | 40 generated requests through the whole graph: answered, invariants, budget honesty, constraints | all gates 100%; valid plan 60% (the rest are justified questions) |
| intake | 26 real phrasings → structured request | 96% of cases fully correct, 97% field accuracy |
| advisor | retrieval quality; grounded answers vs. refusals | 83% / 83%; 100% refusals with nothing invented |
| e2e | 5 multi-turn conversations, plan → change → book → cancel part | 100% |

LLM answers are **recorded and replayed**: CI needs no API key, results are identical on any
machine, and a prompt change that isn't re-recorded fails the build instead of quietly calling
the API. Making that robust needed three things:
- **masking** run-time identifiers (PNRs, trip ids) in the cache key;
- **snapshotting retrieval**, because pgvector's HNSW index orders near-ties differently on
  each build;
- **a gate on replay misses**, because graceful degradation was hiding them.

The known misses are listed in the report rather than tuned away.

**Usage accounting** (`app/llm/usage.py`). Every turn reports its model calls, tokens and time.
The UI shows them under "What I did", and the evals total them. Groq's per-minute limits are
waited out using the server's own retry hint; a daily quota fails fast.

**Tracing** (`app/observability.py`, optional). With `LANGFUSE_PUBLIC_KEY` and
`LANGFUSE_SECRET_KEY` set (and `pip install -e ".[observability]"`), every graph run becomes a
Langfuse trace: nodes and LLM calls with prompts, tokens and latency, grouped by conversation
and user. Prompts are traced after redaction. Verified against Langfuse SDK 5.3: spans are
produced and exported, and an unreachable host never affects planning.

**CI** (`.github/workflows/ci.yml`):
- **backend**: ruff, migrations plus `alembic check`, the full test suite on a pgvector
  service, seed and index, then all evals, with the report posted to the run summary;
- **frontend**: typecheck and build;
- **docker**: the image builds.

Advisor answers had shown raw `<sub>` tags in the chat. Replies are now plain markdown
everywhere.

## Phase 5: web app

```bash
cd backend && python -m app.api            # API on :8000 (also serves frontend/dist if built)
cd frontend && npm install && npm run dev  # UI on :5173, proxies /api to :8000
```

**UI** (`frontend/`, React 19 + TypeScript + Tailwind + Leaflet). Chat on the left; the plan on
the right in four tabs:
- **Itinerary**: journeys leg by leg, the hotel, a day-by-day timeline with weather, local tips
  with sources, and a "what changed" banner on every new version.
- **Map**: numbered stops in visiting order, one colour per day, routes from the hotel.
- **Budget**: cost breakdown against the budget, per person and per night.
- **Bookings**: PNRs and ticket status, payments and refunds, the audit trail, plus demo
  controls to inject faults or simulate supplier events.

Options the planner offers become buttons, "Approve & book" appears when a plan is waiting, and
progress streams live while the agents work. Each step is announced when it starts (the
parallel searches show as running together), and the UI paces the display so every step stays
readable, about a second for the searches. The server still works at full speed. The conversation id lives in the URL, so a reload
or a shared link resumes it from the server.

**API** (`backend/app/api/`):

| Endpoint | |
|---|---|
| `POST /api/chat` | One message. Server-sent events: `thread`, a `progress` per finished graph step, then `result` (reply, plan, options, bookings, map data) |
| `GET /api/threads/{id}` | Where a conversation stands |
| `GET /api/threads/{id}/trip` | Bookings, payments, audit trail |
| `POST /api/threads/{id}/disruptions` | Simulate a supplier event (demo mode) |
| `GET/PUT /api/demo/faults` | Inject booking faults (demo mode) |

- **A closed tab can't cut a booking in half.** Each turn runs in its own task feeding a queue,
  and the response only reads the queue. If the browser disconnects, the turn still finishes
  and is checkpointed.
- **One turn per conversation at a time.** A second message gets a 409.
- **Failures are reported, not leaked.** A crash becomes an `error` event with a generic
  message; details go to the log.
- **Running out of LLM quota.** A daily-quota 429 from Groq fails fast instead of retrying.
  Short replies ("approve", "2") still work without the model, and anything else gets an honest
  "try again later".
- The chat shows a short `brief` (what changed, summary, next step); the CLI still prints the
  full plan from `reply`.

Bugs found by driving the real UI with Playwright, all fixed:
- Newer browsers return a Promise from `scrollIntoView`, so an arrow-bodied React effect handed
  React a non-function cleanup, which blanked the page on first load.
- The page fetched a new conversation's state before its first turn had saved anything, and
  the 404 reset the conversation.
- A bare "approve" was misread when the model re-extracted trip details from the history.

## Phase 4: booking, cancellations and disruptions

Approving a plan books it. Suppliers and the payment provider are mocks behind real interfaces
(`booking/gateway.py`): a Cleartrip/IRCTC/hotel-channel adapter would implement the same
`requote / hold / confirm / release / cancel` and `charge / refund` calls.

**Saga booking** (`booking/service.py`). A trip spans several suppliers with no shared
transaction, so every step has an undo:

| Step | If it fails |
|---|---|
| 1. Re-price everything | Nothing to undo. A rise of more than max(₹500, 2%) needs the traveller's consent; a sold-out item stops the booking |
| 2. Hold each item | Release the holds already taken |
| 3. Charge once for everything | Release all holds |
| 4. Confirm each hold | Void tickets already issued, release the rest, refund the payment |

- **Crash safety.** Intent is written before each supplier call, and every step and undo goes to
  an audit trail (`booking_events`).
- **Idempotency keys** (`trip:version:component`, `trip:version` for the payment): a retry after
  a timeout books and charges nothing twice. A retry after a rolled-back failure gets a new
  payment attempt, so it never reuses a refunded payment.
- **Refunds** go back against the payment that bought the item.

**Decisions stay with the traveller.** A price rise, a sold-out hotel or a failed step comes
back as numbered options: book at the new total, find alternatives to just the item that
changed (everything else stays pinned), retry, or leave it. Options carry an `action`, and the
graph executes it. "1", "yes" and "approve" are checked in code after the model, so a short
reply can't be misread.

**Cancellation.** "Cancel the hotel" or "cancel my trip" first shows what each policy refunds,
for example *"₹180 fee until 48h, 25% deducted until 12h…"*, and cancels only after a yes.
Suppliers that fail to cancel are reported; nothing is refunded for them.

**Disruptions** (`booking/disruptions.py`, `TripPlanner.notify`). Supplier events enter the
graph through their own route:

| Event | What happens |
|---|---|
| Delay | No question asked: the journey is shifted, the itinerary rebuilt, plus warnings (late check-in, connections, airline delay rights) |
| Flight/train cancelled, waitlist not confirmed | Full refund. Up to 3 replacements with confirmed seats that still fit the trip, each priced after the refund, plus "just refund it" and "cancel the trip" |
| Hotel overbooked | Comparable hotels nearby, same star rating or better |

A rebooking buys the new ticket before cancelling the old one, so the traveller is never left
with neither. It produces a new plan version with a "what changed" summary.

**Fault injection** makes every path reproducible in tests and demos. Price rules persist (the
market); other faults fire once, like real transient errors.

```bash
python -m app.cli plan "Goa from Lucknow 15-18 Jan, 2 adults, 90k" -a "approve" -a "1" \
    --fault "price:stay=+12%"            # also: payment=declined, requote:stay=sold_out,
                                         # hold:return=error, confirm:stay=error, cancel=error
python -m app.cli disrupt --thread <id> cancelled outbound      # then: plan "1" --thread <id>
python -m app.cli disrupt --thread <id> delayed return --delay 150
python -m app.cli trip-status --thread <id>                     # bookings, payments, audit trail
```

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
answer and the plan stays pending; a change triggers a re-plan. Nothing is booked or charged
before approval.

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
| 56 cities | Metros, heritage and beach destinations, and hill towns, including Shillong (Meghalaya), Nainital, Mussoorie, Dharamshala, Kodaikanal, Khajuraho, Kanyakumari, Mahabaleshwar, Aurangabad (Ajanta–Ellora), Puri, Tirupati and Gokarna. Aliases and renames resolve (Bangalore, Bombay, Sri Vijaya Puram→Port Blair, Meghalaya→Shillong) |
| 174 areas | Real neighbourhoods with tags (`beach`, `old_city`, `near_station`, `houseboat`…) for "stay near X" |
| 42 airports, ~1,170 flights | 5 fictional airlines (budget and full-service), hubs, one-stop and self-transfer connections, seasonal airports (Jaisalmer only Oct–Mar) |
| 48 stations, ~1,440 trains | Rajdhani, Shatabdi, Vande Bharat, Superfast, toy trains, and long-distance expresses (Delhi–Kerala, Kolkata–Kanyakumari…), often not daily. Classes SL/3A/2A/1A/CC/EC, RAC/waitlist, 60-day booking window |
| ~960 bus routes | Regional operators. Every road-only hill town is connected, and the Leh highways are seasonal |
| ~970 hotels, ~2,600 room types | Fictional names. Hostels to 5★, resorts, heritage havelis, houseboats, desert camps. Refundable and non-refundable rates |
| ~50 travel guides | Wikivoyage pages for the original 44 destinations (not yet the 12 added ones) plus rail travel, cuisine and permit regions, about 2,200 passages (`data/reference/guides.json`). Text by Wikivoyage contributors, CC BY-SA 4.0 |
| 385 attractions | Real sights with opening hours, closed days, seasons, fees and durations (`data/reference/attractions.json`). Hand-compiled; check the details before relying on them |
| Climate normals | 5-year monthly averages per city from Open-Meteo history (`data/reference/climate_normals.json`) |

The 12 added destinations, the long-distance trains and the extra hotels in small towns come from
a second generation pass with its own random stream (generator v3): every original row is
unchanged, so recorded evals still replay.

Towns without an airport or railway (Manali, Rishikesh, Darjeeling, Ooty, Munnar, Coorg…) are reached
through computed **gateways**: the nearest airports and stations, with road distance and drive time.

*Caveats:* coordinates are approximate, and the climate model runs warm in Himalayan valleys
(it shows Manali's January low as about 3°C; the real figure is around −2°C).

## Running it

Everything in Docker: see [Quick start](#quick-start). For development, prerequisites are
Python 3.12+, Node 20+ and Docker.

```bash
docker compose up -d postgres              # Postgres 17 + pgvector on localhost:5433
cp .env.example .env                       # then fill in keys

cd backend
python -m venv .venv && .venv/Scripts/activate   # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
alembic upgrade head
python -m app.cli seed
python -m app.cli index-guides             # downloads the embedding model once (~130 MB)
```

Then either the web app (`python -m app.api` and, in `frontend/`, `npm install && npm run dev`,
then open http://localhost:5173) or the CLI (`python -m app.cli chat --trace`).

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
python -m app.evals             # eval suites (LLM ones replay recordings; see docs/EVALS.md)
```
