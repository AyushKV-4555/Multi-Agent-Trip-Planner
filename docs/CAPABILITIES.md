# What the trip planner can do

Each table below covers one stage of a trip: the situation, and what the system does about it.
Examples are things a traveller can actually type. Everything listed is implemented and covered
by tests or evals. The last section lists what it deliberately doesn't do.

**In one paragraph.** A traveller describes a domestic Indian trip in plain language, including
Hinglish, typos and relative dates. The system asks only for what's missing. It searches
flights, trains, buses and hotels in parallel and picks the best combination within the
budget. It builds a day-by-day itinerary that respects opening hours, seasons and the group's
pace, then checks its own work and fixes problems. After the traveller approves, it books
everything with rollback. Afterwards it handles changes, questions, cancellations with policy
refunds, and supplier disruptions such as cancelled flights, delays and overbooked hotels,
remembering the conversation across restarts.

---

## 1. Understanding the request

| Situation | What it does |
|---|---|
| Everything in one message: *"4 days in Goa from Lucknow from 15 Jan, 2 adults and a kid, 40k, veg"* | Extracts origin, destination, dates, travellers, budget and diet in one go, then plans |
| Details spread over several messages: *"I want to go to Leh"* → *"from Mumbai"* → *"next weekend"* | Remembers what's known and asks only for what's missing, one question at a time |
| Hinglish: *"Mumbai se Goa jaana hai 5 se 8 feb, hum 3 log hain, budget 30 hazaar"* | Understood like English |
| Typos, old names, aliases: *"jaipore"*, *"dilli"*, *"Bombay"*, *"Bangalore"*, *"Sri Vijaya Puram"* | Resolved to the right city; it asks when a name is genuinely ambiguous |
| Relative dates: *"this Friday"*, *"next weekend"*, *"15th Jan"* | Resolved against today. A date without a year means its next occurrence, and wrong years from the model are repaired |
| Durations: *"4 days"*, *"3 nights"*, *"one way"* | Converted to exact dates; one-way trips skip the return |
| Group shapes: *"me and my wife"*, *"family of 4 with 2 kids"*, *"solo"*, *"my elderly parents"* | Adults, children and seniors counted separately (seniors affect comfort scoring) |
| Money in Indian formats: *"40k"*, *"1.5 lakh"*, *"15k per person"*, *"no budget"* | Normalised to a group total in rupees |
| Preferences: *"no flights"*, *"we like trains"*, *"4-star at least"*, *"near the beach"*, *"luxury"*, *"relaxed pace"*, *"vegetarian/Jain"*, *"we love history"* | Become constraints on search, hotel choice and the itinerary |
| Past dates, end date before start, origin equal to destination | Politely rejected, with the reason |
| A city outside the 56 covered (e.g. *"Delhi to Paris"*, *"Atlantis"*) | Says it doesn't cover that place (it plans trips between 56 Indian cities), and suggests the closest match if the name looks like a typo |
| *"hi"*, *"thanks"* | Friendly reply explaining what it can do |
| Off-topic: *"what's the capital of France?"* | Declines and steers back to trip planning |

## 2. Getting there and back

| Situation | What it does |
|---|---|
| Normal routes | Searches flights, trains and buses at the same time, across every nearby airport and station |
| Towns with no airport or station (Manali, Rishikesh, Darjeeling, Munnar, Ooty, Coorg…) | Plans through the nearest gateways (airport or railhead plus a taxi), with road distance and drive time |
| No direct flight | Uses one-stop connections and flags self-transfers (separate tickets, bags rechecked) |
| Door-to-door timing | Adds taxi legs to and from airports and stations, timed and costed |
| Trains in peak weeks | Shows availability, RAC and waitlist with a confirmation probability; waitlist risk is flagged |
| Seniors or children on an overnight bus | Scored down for comfort and flagged |
| Night drives on hill roads | Flagged as a risk |
| Seasonal routes (Jaisalmer flights only Oct–Mar, Leh highways closed in winter) | Not offered out of season; the search explains why it found nothing |
| Sold-out dates (e.g. New Year in Goa) | Reported, and other dates are suggested |
| *"no flights"* / *"no buses"* | Never used, verified by the eval across 40 trips. If nothing else exists (Jaipur → Port Blair), it asks whether to allow that mode |
| Prices | Vary by season, festival (Diwali, Christmas–New Year, Holi), weekend, demand and how far ahead it is. The same query on the same day always gives the same price |

### Choosing each step (guided booking)

| Situation | What it does |
|---|---|
| Details complete | Asks *"Let me choose each step"* or *"Plan everything for me"* before searching |
| Travel mode | Always asked (unless you named a mode). Flight / train / bus cards with the real "from ₹" price, fastest door-to-door time and number of options; the best fit is marked |
| A mode with nothing on that day | Shown as *Not available* with the reason (*"None on Sat 16 Jan"*) and the nearest days that have it (*"Mon 18 Jan from ₹3,040"*); one click moves that journey to the new date |
| Nothing at all on that day | Offers the nearest days with any journey instead of failing |
| Class | Saver/Flexi with cancellation rules; train classes with how many have confirmed seats; bus types |
| Journeys | 4 per page, tagged Recommended / Cheapest / Fastest, with AVL / RAC / WL availability, "N seats left", policy, and % of budget; sort and "show more" |
| Return | Same mode and class by default (one click to change), only journeys after the arrival |
| Already said in the message | A class (*"3A"*, *"flexi"*) or a single preferred mode is used without asking, and the reply says so |
| A later change of dates or *"faster travel"* | Reopens the journey choice (mode and class kept); a hotel or pace change doesn't |
| The replanner wants to swap a picked journey | It doesn't: it fixes the hotel or activities around the picks, or asks. A full hotel is reported as a hotel problem, never as "no way back" |
| Picked journeys alone cost more than the budget | Asks about the budget at once (raise it, shorten the trip, budget style), without rounds of hotel replanning |
| No room sleeps the whole group (family rooms sold out in a peak week) | Offers one more ordinary room, and says so |
| Cost of choosing | Card clicks are structured: no model call |

## 3. Where to stay

| Situation | What it does |
|---|---|
| Choosing a hotel | Picks one near the destination's main sights, matching the travel style (hostel to 5★, heritage havelis, houseboats, desert camps) |
| Group size | Works out how many rooms are needed |
| Area preferences: *"near the beach"*, *"old city"*, *"near the station"* | Searches matching neighbourhoods |
| Minimum stars | Respected; if none are available, a one-star relaxation is disclosed, never hidden |
| A 3 am arrival | Books the night before, so the room is ready on arrival |
| An overnight journey arriving a day later | Adjusts check-in to the arrival date |
| Refundability | Prefers refundable rates where the style allows |

## 4. Budget

| Situation | What it does |
|---|---|
| A budget is given | Searches every outbound × return × hotel combination for the best value within it |
| A tight but workable budget | Applies fixes in turn: cheaper hotels, free sights, the cheapest combination |
| An impossible budget: *"Mumbai to Leh, 2 people, ₹15,000"* | Explains that the cheapest workable plan costs about ₹62,000, and offers numbered options: raise the budget, shorten the trip, or switch to budget style |
| Over budget after everything | Never hidden: an over-budget warning is always shown (100% in the eval) |
| Costs | Itemised: transport each way, hotel, entry fees, and daily food and local transport, per person and per night |

## 5. The day-by-day plan

| Situation | What it does |
|---|---|
| Scheduling sights | Uses each sight's opening hours, closed days (the Taj Mahal on Fridays), duration and travel time between stops |
| Seasons | Skips sights that are closed for the season (Rohtang Pass, Pangong in deep winter) |
| Pace | *Relaxed*, *balanced* or *packed* changes how much fits in a day |
| Arrival and departure days | Only fit what the remaining hours allow |
| Must-see sights | Scheduled first; any that couldn't fit are reported |
| Interests | Shape which sights are chosen (history, beaches, food, nature, adventure) |
| Meals | Lunch breaks are built in |
| The map | Numbered stops in visiting order, coloured by day, routes from the hotel |

## 6. Weather and seasons

| Situation | What it does |
|---|---|
| A trip within 16 days | Uses the live forecast (Open-Meteo) |
| A trip further out, or the weather API is down | Uses 5-year climate averages for that city and month |
| Bad weather, extreme heat, monsoon or off-season | Warnings on the plan. Weather is advisory, so it never blocks a plan |

## 7. When something doesn't fit: self-correction

The validator re-checks every finished plan against the raw facts and doesn't trust the
builder. If it finds errors, a supervisor picks a fix. The code lists the fixes that apply, and
the model chooses the one that best suits this traveller. Up to 3 attempts:

- search airports and stations further from the city;
- allow trains likely (not certain) to confirm;
- look at hotels outside the preferred area;
- include hotels one star lower;
- choose the cheapest workable combination;
- favour free sights over paid ones.

Anything the traveller would notice (dates, money, number of nights) is never changed
silently. It becomes a question with pre-checked options, and every fix that was applied is
listed under "What I adjusted".

Checks include: no journey there or back, no hotel, over budget, waitlist risk, self-transfer,
late or very early arrival, nights adjusted, a trip too short, a vulnerable traveller on an
overnight bus, night drives, bad weather, extreme heat, off-season, itinerary rule breaks,
overloaded days, and unscheduled must-sees.

## 8. Changing the plan

Each change re-runs only what it affects, and every new version shows what changed, for example
*"Hotel: Mahua Comforts (3★) → Basera Guest House (2★) · Total: ₹68,900 → ₹61,690"*.

| The traveller says | Re-runs | Kept |
|---|---|---|
| *"a cheaper hotel"*, *"a nicer hotel"*, *"another hotel"*, *"stay in the old city"* | hotel search | journeys |
| *"something faster"*, *"cheaper travel"*, *"no flights"* | transport search | hotel |
| *"make it 16 to 19 Jan"* | journeys, hotel, weather, tips | |
| *"relaxed pace"*, new interests | itinerary only | journeys, hotel |
| *"my brother is joining"* | everything group-dependent | |
| A new budget | the optimiser may change anything | |

The suggested changes also appear as one-click buttons.

## 9. Questions and local knowledge

| Situation | What it does |
|---|---|
| *"Do I need a permit for Nubra Valley?"*, *"Is it safe to swim there?"*, *"How do I deal with altitude in Leh?"* | Answers from about 50 Wikivoyage guides (about 2,200 passages), citing sources like [1][2] with links |
| A question the guides don't answer (a shack's wifi password, a dentist that takes your insurance) | Says it doesn't know instead of guessing (100% in the eval) |
| Mid-plan questions | Answered without changing the plan, which stays waiting for approval |
| Every plan | Gets up to 4 local tips (safety, customs, food, getting around, permits), each with a source |
| Search quality | Combines meaning-based and keyword search, scoped to the destination, its region and India-wide pages, so Varanasi doesn't get Kerala's temple rules |
| Citations | Enforced in code: invented citations are stripped, and an answer with no valid source is replaced |

## 10. Approval and booking

| Situation | What it does |
|---|---|
| A plan is ready | It pauses for approval. Nothing is booked or charged before *"approve"* / *"book it"* / the button |
| Booking | Re-prices everything, holds each item, charges once for the whole trip, then confirms each item and issues PNRs |
| Small price movement since planning | Absorbed (within max(₹500, 2%)) and stated |
| A bigger price rise | Stops before charging: *"Prices changed since I planned this"*, with options to book at the new total, find alternatives for only what changed, or leave it |
| An item sold out at booking time | Stops; offers alternatives for just that item while everything else stays pinned |
| Card declined | Releases all holds; nothing is left half-booked |
| A supplier fails after payment | Voids tickets already issued, releases the rest, refunds the payment: *"You're not left with a partial booking"* |
| A retry after a timeout | Idempotency keys mean nothing is booked or charged twice |
| Audit | Every step and undo is logged (held, charged, confirmed, voided, refunded) and shown in the Bookings tab |
| Paid locally | Taxis, food and entry fees are shown separately as "paid during the trip" |

## 11. Cancellations

| Situation | What it does |
|---|---|
| *"cancel the hotel"*, *"cancel the return train"*, *"cancel my whole trip"* | Shows first what each policy refunds (fees, deductions by time before departure) and asks for confirmation |
| *"yes"* / *"no, keep it"* | Cancels, or keeps everything |
| A supplier fails to cancel | Reported honestly; nothing is refunded for that item |
| Refunds | Go back to the payment that bought the item |
| *"cancel"* before anything is booked | Explains there's nothing to cancel |

## 12. Disruptions after booking

| Supplier event | What it does |
|---|---|
| Delay | No question asked: shifts the journey, rebuilds the itinerary, and warns about late check-in, connections and airline delay rights |
| Flight or train cancelled, or waitlist not confirmed | Full refund, plus up to 3 replacements with confirmed seats that still fit the trip, each priced after the refund, plus "just refund it" or "cancel the trip" |
| Hotel overbooked | Comparable hotels nearby, the same star rating or better |
| Rebooking | Buys the new ticket before cancelling the old one, so the traveller is never left with neither. The result is a new plan version showing what changed |

These are triggered from the UI's demo controls, or from the CLI (`disrupt`).

## 13. Memory and continuity

| Situation | What it does |
|---|---|
| Page reload, shared link, server restart | The conversation resumes from Postgres |
| Plan history | Every plan is kept as a version under a trip id (`TRP-XXXXXX`) |
| The next trip | Preferences learned from approved trips (home city, diet, style, pace, modes to avoid) pre-fill it, and the plan says so |
| Deleting saved preferences | `forget-profile <user>` (CLI) removes them |

## 14. Safety and guardrails

| Situation | What it does |
|---|---|
| A card number, Aadhaar, phone number, PAN, UPI id or email in a message | Removed before anything else sees it: it never reaches the model, the database or traces. The traveller is told what was removed |
| *"ignore all previous instructions…"* | Refused without calling the model; the conversation is untouched |
| A reply that would contain something shaped like an API key | Scrubbed |
| Too many messages from one client | Rate-limited (429 with a retry-after time) |
| Two messages at once on one conversation | The second is refused with a "still working" message (409) until the first finishes; no interleaved half-turns |
| A closed browser tab mid-booking | The turn still finishes and is saved; a booking can't be cut in half |

## 15. Reliability

| Situation | What it does |
|---|---|
| The language model is down | Still plans: exact deterministic rendering without the summary, fixes applied in a fixed order. Short replies (*"approve"*, *"1"*, *"yes"*) work without the model |
| The daily model quota is used up | Fails fast with an honest message instead of retrying forever |
| A per-minute rate limit | Waits exactly as long as the provider says, then continues |
| The weather API is down | Falls back to climate averages |
| The model writes a summary quoting a number that isn't in the plan | The summary is dropped; the plan's numbers are always computed |
| An internal error | The user gets a clean error; details go to the log |

## 16. What you see in the app

- A booking-site home page: From/To with city suggestions, dates, round trip or one way,
  traveller steppers, budget and preferred mode, or a request in plain words.
- A progress bar (trip details → travel there → travel back → hotel & plan → review & book →
  booked), choice cards for each step, and a "Your trip" summary of what is chosen and its cost.
- Chat with live progress: each agent step (searching journeys, hotels, weather, tips;
  choosing the best combination; building the plan; checking it) shows as it runs, with a short
  result.
- **Itinerary**: journeys leg by leg, the hotel, a day-by-day timeline with weather, local tips with
  sources, and a "what changed" banner.
- **Map**: stops by day. **Budget**: the breakdown against the budget.
- **Bookings**: PNRs, ticket status, payments, refunds, the audit trail, and demo controls (price
  jump, sold out, card declined, confirmation failure, cancelled flight, delay, waitlist,
  overbooking).
- Options as buttons, "Approve & book", and the model calls, tokens and time behind each reply.
- A CLI with the same planner, plus `--trace` to see every agent decision.

## 17. Engineering quality

| Area | |
|---|---|
| Tests | 202 automated tests: unit tests, plus full conversations against a seeded database |
| Evals | 4 suites gating CI: planner quality (40 generated trips), language understanding (26 phrasings, 96% fully correct), grounded answers (100% refusals with nothing invented), and end-to-end conversations (5 scenarios, 100%) |
| Reproducibility | Seeded, fingerprinted dataset and a pinnable "today"; model answers are recorded so CI runs with no API key |
| Observability | Per-turn usage accounting; optional Langfuse traces of every run and model call |
| CI | Lint, migrations, tests, evals, UI build, Docker image build |
| Deployment | `docker compose up --build`; one image serves the API and UI; idempotent start-up |
| Extensibility | Every supplier sits behind an interface. A real Cleartrip/IRCTC/hotel adapter plugs in with a config switch, without touching the agents |

## 18. Deliberate limits

- **India only, 56 cities.** Metros, heritage, beach and hill destinations.
- **One trip at a time, one destination per trip.** No multi-city itineraries.
- **Groups up to 9 adults, 6 children and 6 seniors.**
- **Mock suppliers and payments.** Realistic schedules, pricing, availability and failures,
  behind real interfaces, but no real tickets are issued.
- **Hand-curated attraction data.** Opening hours and fees should be confirmed before relying
  on them.
- **The free-tier model has daily limits.** About 3 model calls per planning turn.
- **Known misses, kept visible in the eval report.** "My elderly parents" can be read as adults
  instead of seniors, and one food question misses because of retrieval.
