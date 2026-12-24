# Trip Planner: a conversational AI booking assistant for India

Tell it where you want to go, in English or Hinglish. It asks only for what is missing, lets you
pick transport and a hotel from real-looking options, checks the budget and finds a cheaper
combination if needed. It then writes a day-by-day itinerary around the weather and local
knowledge, double-checks the plan, and books it.

> "Mumbai se Goa jana hai 10 se 14 Feb, hum 2 log, budget 50k, beaches aur seafood pasand hai"

One LangGraph workflow with a shared state, persisted in PostgreSQL, so a page refresh or a
server restart picks up exactly where you left off. Transport and hotels come from deterministic
mock suppliers behind small interfaces. Weather is live (Open-Meteo), and the travel guides are
real (Wikivoyage, CC BY-SA).

## What it does

| Feature | How |
|---|---|
| **Conversation** | One structured-extraction call (`ChatGroq.with_structured_output`) per message reads origin, destination, dates, travellers, budget, mode, interests and preferences. Relative dates ("next Friday", "kal") and Hinglish both work. Short replies like "2", "haan" or "train" are handled by rules with no model call. Missing details are asked for together, and the optional budget question is asked only once. |
| **Transport** | Asks flight / train / bus, unless you already said which. Each mode card shows the price from, the fastest journey and the number of options, or why the mode is impossible ("No airport near Ooty" becomes a flight to Coimbatore plus a road transfer). You then pick the outbound and return journeys. |
| **Hotels** | Ten hotels per city, ranked by rating, value, your wishes (pool, family, budget…) and the budget share left. Rooms are worked out from the group size. |
| **Budget** | Fares × travellers, plus room-nights, plus food and local-transport estimates scaled by city cost, compared with your budget. If you're over, the optimiser tries every combination and offers the one that fits with the fewest changes. If nothing fits, it says how much the cheapest trip costs and lets you raise the budget or keep your plan. |
| **Weather** | Open-Meteo 16-day forecast; for dates further out, 5-year monthly averages. Warnings for rain, heat, cold and storms. If the forecast fails, it falls back to averages, or says "unavailable". |
| **Local knowledge (RAG)** | About 1,900 passages (Wikivoyage sections plus curated sights with hours, fees and closing days) embedded locally with FastEmbed (`bge-small-en-v1.5`) into a FAISS index cached on disk. Retrieval is filtered by city with a relevance threshold. With no relevant passage, it says so instead of guessing, and makes no model call. |
| **Itinerary** | The LLM writes structured days (times, places, meals, a tip) from the arrival and departure times, the hotel, interests, preferences, weather, sights and guide notes. If the LLM is unavailable, a rule-based plan is built from the curated sights instead. |
| **Self-correction** | Python checks the finished plan: details, dates, both journeys and their order, hotel, a stale budget, over budget, itinerary length and dates, and sights scheduled on their closing day. Safe problems are fixed automatically (recalculate, re-date, or rewrite the itinerary with the problems as feedback). The rest go back to the traveller. At most 2 automatic rounds, then it warns instead of looping. |
| **Booking & cancellation** | The review page shows journeys, hotel, costs, weather, itinerary and tips, and asks for confirmation. Confirming saves the trip and booking (`TRP-XXXXXX`) in Postgres. **My bookings** lists them; cancelling asks first, then deletes the record. No payments. |
| **Memory** | Conversation state (details, step, selections, itinerary, booking) lives in LangGraph's Postgres checkpointer. Home city, usual mode, hotel tier and interests are remembered at booking and prefill the next trip. |

## Architecture

```
React (Vite + Tailwind)  ──SSE──▶  FastAPI  ──▶  LangGraph workflow  ──▶  services (plain Python)
   search form, cards,               /api/chat        one StateGraph,          transport · hotels · budget
   chat, review, bookings            /api/bookings    interrupts at choices    weather · validation · RAG
                                         │                    │                       │
                                         └──── PostgreSQL: app tables (SQLAlchemy) + checkpoints ┘
                                                              Groq (gpt-oss-120b) via LangChain
```

### The workflow

```mermaid
graph TD
  start([start]) --> collect_details
  collect_details --> check_details
  check_details -->|missing| ask_details -->|reply| collect_details
  check_details -->|first incomplete step| choose_mode & search_transport & pick_transport & search_hotels & pick_hotel & calculate_budget
  choose_mode --> search_transport --> pick_transport
  pick_transport -->|outbound, then return| pick_transport
  pick_transport --> search_hotels --> pick_hotel --> calculate_budget
  calculate_budget -->|over budget| optimise_budget
  optimise_budget -->|accept / keep| fetch_weather
  calculate_budget --> fetch_weather --> retrieve_knowledge --> write_itinerary --> validate_plan
  validate_plan -->|issues| correct_plan
  correct_plan -->|auto-fix| write_itinerary & validate_plan
  correct_plan -->|needs you| check_details & optimise_budget
  validate_plan -->|ok| review
  review -->|confirm| save_booking --> done([end])
  review -->|change hotel / transport / details| check_details
```

Three ideas keep it simple:

1. **One interrupt per waiting node.** `ask_details`, `choose_mode`, `pick_transport`,
   `pick_hotel`, `optimise_budget` and `review` call `interrupt(payload)`. The payload is what
   the UI draws (cards, budget, review). The API resumes with `{"choice": …}` (a card click,
   no LLM), `{"text": …}` (free text, one LLM call) or `{"form": …}`. Code before an interrupt
   is deterministic, because LangGraph re-runs the node on resume.
2. **One router.** After any change, nodes go to `check_details`, which sends the flow to the
   first step that is still incomplete. Changing a detail clears only what depended on it:
   new dates clear journeys and hotel, a new budget clears only the budget check, and new
   interests clear only the itinerary.
3. **The LLM does language, Python does decisions.** The model reads messages, answers from
   retrieved passages and writes itineraries. Availability, prices, budgets, validation and
   routing are plain, testable Python.

The state is one `TypedDict` ([backend/app/graph/state.py](backend/app/graph/state.py)) holding
JSON-ready dicts, so it checkpoints cleanly and goes to the browser unchanged. Runtime
dependencies (model, knowledge base, DB sessions, clock) are injected as LangGraph's runtime
context and never checkpointed.

## Tech stack

Python 3.12+ · FastAPI · LangGraph (StateGraph, interrupts, Postgres checkpointer) ·
LangChain (prompt templates, `with_structured_output`, text splitter, FAISS) · Groq
`openai/gpt-oss-120b` · FastEmbed · FAISS · PostgreSQL 17 · SQLAlchemy 2 (async) + Alembic ·
Pydantic · Open-Meteo · React 19 + TypeScript + Vite + Tailwind · Docker · GitHub Actions.

## Project structure

```
backend/
  app/
    main.py            FastAPI app + entry point (python -m app.main)
    config.py          settings from env / .env
    api/               HTTP routes, SSE chat stream, conversation snapshot
    graph/             state.py (TypedDict + Deps), nodes.py (one function per step), workflow.py
    services/          cities, transport, hotels, budget, weather, validation, itinerary, llm, bookings
    prompts/           the three prompt templates (extract, answer, itinerary)
    knowledge/         RAG: documents, FAISS index, embeddings; data/ holds the curated JSON
    models/            SQLAlchemy tables: users, user_preferences, conversations, trips, bookings
    schemas/           Pydantic models shared by graph, LLM and API
    database/          engine and sessions
  migrations/          Alembic (one initial migration)
  tests/               flows, persistence, services (scripted LLM, no API key needed)
frontend/src/          App, api client, components (SearchForm, Steps, Itinerary, Chat, Bookings…)
docker-compose.yml     Postgres + app
```

## Run it

You need Docker, Python 3.12+ and Node 20+. Put a free [Groq](https://console.groq.com) key
in `backend/.env` (copy `backend/.env.example`). Without a key the app still runs: forms and
cards work, and itineraries use the rule-based fallback.

**Everything in Docker:**

```bash
docker compose up --build        # http://localhost:8000
```

**Local development:**

```bash
docker compose up -d postgres
cd backend
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
alembic upgrade head
python -m app.main                                     # API on :8000 (builds the FAISS index on first run, ~1 min)

cd ../frontend
npm install
npm run dev                                            # UI on :5173, proxies /api to :8000
```

## Tests

```bash
cd backend && pytest -q          # needs the Postgres container; no API key, no network
```

The LLM is replaced by a scripted fake that records every prompt, and embeddings by a
keyword-hashing stand-in, so tests are fast and deterministic. They cover:

| # | Flow | Test |
|---|---|---|
| 1 | Natural-language (Hinglish) details extracted | `test_natural_language_details_are_extracted` |
| 2 | Only missing details asked, never twice | `test_asks_only_for_missing_details_once` |
| 3–4 | Transport chosen and saved in state | `test_transport_selection_is_saved` |
| 5 | Hotel chosen, rooms for the group | `test_hotel_selection_is_saved` |
| 6 | Budget arithmetic | `test_budget_is_calculated`, `test_budget_arithmetic` |
| 7 | Cheaper alternative offered / gap explained | `test_cheaper_alternative_is_offered_and_applied`, `test_impossible_budget_explains_gap_and_can_be_raised`, `test_optimiser_prefers_fewest_changes_within_budget` |
| 8 | Weather: forecast, averages, failure, warnings | `test_weather_forecast_climate_fallback_and_warnings` |
| 9 | Grounded answers, "don't know" without passages | `test_questions_are_grounded_in_the_guides`, `test_retrieval_is_filtered_by_city` |
| 10 | Itinerary from weather + knowledge | `test_itinerary_uses_weather_and_local_knowledge` |
| 11 | Self-correction and its limit | `test_plan_is_self_corrected`, `test_correction_gives_up_after_the_limit` |
| 12–14 | Booking saved, listed, cancelled (deleted) | `test_booking_listing_and_cancellation` |
| 15 | Resume after a backend restart | `test_conversation_survives_a_backend_restart` |

## Limits (by design)

- Transport and hotels are mock suppliers: deterministic and rule-based, not live inventory.
  A real supplier would replace `services/transport.py` and `services/hotels.py`.
- 56 destinations in India; round trips with one mode both ways; no connecting journeys.
- No login (an anonymous id in the browser), no payments, no refund rules.
