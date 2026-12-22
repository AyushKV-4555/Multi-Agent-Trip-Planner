# Evaluations

Four suites, one command, and a CI gate. Unit and integration tests check that the code does
what it says. The evals measure how well the system does its job on realistic inputs, and
fail the build when that regresses.

```bash
cd backend
python -m app.evals                       # all suites; LLM suites replay recordings (no key)
python -m app.evals planner               # one suite
python -m app.evals intake --mode record  # call the model for prompts not yet recorded
python -m app.evals --mode record --prune # re-record and drop stale recordings
```

Reports go to `backend/reports/` (`summary.md`, plus JSON per suite with every case). The exit
code is 1 if any gated metric falls below its threshold. In CI the summary is posted to the
run page.

## The suites

| Suite | What it measures | Model | Size |
|---|---|---|---|
| `planner` | Everything after language understanding: search, optimisation, replanning, itinerary, validation | none: extraction is scripted | 40 generated requests |
| `intake` | Messages to structured requests: Hinglish, typos, relative dates, "1.5 lakh", follow-ups, cancellations, yes/no | recorded | 26 cases |
| `advisor` | Retrieval quality, and grounded answers vs. honest refusals | recorded | 9 questions |
| `e2e` | Whole conversations: plan → change → approve → book → cancel part | recorded | 5 scenarios, 14 turns |

### Planner grid (offline)

`planner_eval.py` generates 40 requests from a fixed seed. They cover 12 origins and 24
destinations, four group shapes (solo; couple; family with kids; seniors), four budget levels
(none, ₹2,500, ₹6,000 or ₹15,000 per person per day), three styles, excluded transport modes
and minimum star ratings. Each one runs through the real graph against the seeded dataset with
"today" pinned.

The gates are properties that must always hold:
- **answered**: every request ends in a valid plan or a question, never a crash or dead end;
- **questions offer concrete options**: every question offers options (raise the budget,
  shorten the trip, another date, allow a mode);
- **plan invariants**: dates line up, costs add up, nothing overlaps;
- **budget honesty**: a plan over budget always says so;
- **constraints**: avoided modes never appear, and star minimums are met or the shortfall is
  disclosed.

The valid-plan rate is a floor, not a target. The grid deliberately includes budgets below the
cheapest workable trip and routes that only exist by air with flights excluded (Jaipur → Port
Blair). Those must end in a question, and all 16 such cases did.

### Recorded LLM suites

Every model answer is stored in `app/evals/recordings/<suite>.jsonl`. Each one is keyed by a hash
of the model names, system prompt, messages and output schema. Replay needs no API key and no
network, gives identical results on any machine, and takes seconds.

- **A prompt change is detected, never hidden.** A changed prompt misses its recording. Replay
  mode then fails the `recordings matched` gate instead of calling the API. Agents degrade
  gracefully when the model fails, and a miss *is* a model failure, so without this gate a stale
  recording could pass as a degraded answer. The gate caught exactly that during development.
- **Volatile identifiers are masked in the key only.** Trip ids, PNRs, and payment and hold ids
  change on every run. They are masked in the hash, as VCR-style record/replay tools do, so
  a conversation that has booked something still replays. The model always sees the real text.
- **Retrieval is snapshotted with the answers.** pgvector's HNSW index is approximate, and its
  graph is built randomly. Two machines indexing the same guides agreed on cosine similarities
  to 3–4 decimals but ordered near-ties differently, which changes the prompt. Record mode
  saves the passages each question retrieved, and replay serves them back. Retrieval quality is
  measured separately, live and with a tolerant metric: does an expected guide section appear
  in the relevant top 5?
- **Recording respects a free tier.** Groq's free tier allows 8,000 tokens per minute and 100
  requests per day. Rejected requests still use up the daily quota. Record mode spaces live
  calls (`EVAL_RECORD_INTERVAL`, 14 s by default) instead of retrying into the limit. The first
  unpaced recording spent 21 of 47 requests on 429s; paced runs spent none.

## Current results

All gates pass: locally on Windows (Python 3.14), and in the Linux image (Python 3.12) against a
freshly seeded and independently indexed database, which is what CI does.

| Suite | Metric | Result | Gate |
|---|---|---|---|
| planner | answered (valid plan or question) | 100% | 100% |
| | valid plan rate | 60% (24/40) | ≥ 55% |
| | questions offer concrete options | 100% | 100% |
| | plan invariants / budget honesty / constraints | 100% / 100% / 100% | 100% |
| | within budget (budgeted plans) | 100% | |
| | must-see coverage | 81% | |
| | latency p50 / p95 | 265 ms / 523 ms | |
| intake | cases fully correct | 96% (25/26) | ≥ 85% |
| | intent accuracy / field accuracy | 100% / 97% | ≥ 90% |
| advisor | retrieval: expected section in top 5 | 83% (5/6) | ≥ 80% |
| | answerable: grounded, cited, on-topic | 83% (5/6) | ≥ 80% |
| | unanswerable: refused, nothing invented | 100% (3/3) | 100% |
| e2e | scenarios / turns passing | 100% / 100% | ≥ 80% / ≥ 90% |

**Live costs** (gpt-oss-120b on Groq, at recording time):
- an intake call is about 1,450 tokens;
- an advisor answer is about 1,390 tokens and 0.9 s;
- a full planning turn in the UI took 3 model calls, 4,494 tokens and 3.2 s of model time.

The rest of the turn is deterministic, at a planner p50 of 265 ms.

### Known misses (kept visible on purpose)

- **"Taking my elderly parents… just the three of us"** came out as 3 adults, not 1 adult and
  2 seniors. Seniors change the comfort scoring (no overnight buses), so this matters. The
  fix is a prompt example plus a re-record.
- **"What local food should I try in Jaipur?"** was refused. The eval now pins the cause on
  retrieval, not generation: the `Jaipur › Eat` passage isn't in the relevant top 5 (an
  India-wide food page outranks it). Boosting same-city sections in the fusion step is the
  likely fix. The refusal itself is the correct behaviour given what was retrieved.

## Adding a case

Add an entry to `app/evals/cases/intake.json` or `advisor.json`, or add a `Scenario` in
`e2e_eval.py`. Then run that suite with `--mode record`: only the new prompts call the
model. Commit the case and the recording together.
