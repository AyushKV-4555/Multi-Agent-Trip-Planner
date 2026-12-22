"""Advisor: answers travel questions and writes local tips, grounded in the guide passages.

Grounding rules, enforced in code rather than trusted to the prompt:
  * only passages the retriever marks relevant are shown to the model;
  * the model must cite passage numbers; citations outside the shown set are removed, and an
    answer (or tip) without a valid citation is discarded;
  * with no relevant passages, the advisor says it doesn't know instead of asking the model.
If the LLM fails, the best passage is quoted directly with its source.
"""

import datetime as dt
import logging
import re

from pydantic import BaseModel, Field

from app.domain.guide import GuideTip, Source
from app.domain.trip import DietaryPreference, TripRequest
from app.knowledge.retriever import KnowledgeBase, Passage
from app.llm.base import LLM, LLMError, Message

log = logging.getLogger(__name__)

ATTRIBUTION = "Travel guide text: Wikivoyage contributors, CC BY-SA 4.0."


class Advice(BaseModel):
    text: str
    sources: list[Source] = Field(default_factory=list)
    grounded: bool = True


# ----------------------------------------------------------------- LLM schemas

class AdvisorAnswer(BaseModel):
    answerable: bool = Field(description="False if the passages don't answer the question")
    answer: str = Field(description="Under 120 words, with [n] citations after each claim")
    citations: list[int] = Field(default_factory=list,
                                 description="Numbers of the passages the answer relies on")


class TipDraft(BaseModel):
    text: str = Field(description="One practical tip, under 30 words")
    citation: int = Field(description="Number of the passage that supports it")


class TipsDraft(BaseModel):
    tips: list[TipDraft] = Field(default_factory=list, max_length=5)


ANSWER_SYSTEM = """You answer a traveller's question about travel in India using ONLY the
numbered guide passages below. Cite the supporting passage after each claim, like [2].
If the passages don't contain the answer, set answerable=false and say so briefly.
Guides can be out of date: for permits, fees and timings, suggest confirming locally.
Be concise and practical (under 120 words).

Passages:
{passages}"""

TIPS_SYSTEM = """From the numbered guide passages, pick up to 4 practical tips for this trip
(safety, local customs, food, getting around, permits, health). Each tip must be supported by
exactly one passage: give its number as the citation. Skip anything generic or not relevant to
the trip. Trip: {trip}

Passages:
{passages}"""

_CITE = re.compile(r"\[(\d+)\]")


def _numbered(passages: list[Passage]) -> str:
    return "\n\n".join(f"[{i}] ({p.label}) {p.content}" for i, p in enumerate(passages, 1))


def _sources(passages: list[Passage], used: set[int]) -> list[Source]:
    return [Source(n=i, label=p.label, url=p.url) for i, p in enumerate(passages, 1) if i in used]


class Advisor:
    def __init__(self, llm: LLM, kb: KnowledgeBase) -> None:
        self._llm = llm
        self._kb = kb

    async def answer(self, question: str, city_ids: list[str],
                     history: list[Message] | None = None) -> Advice:
        hits = await self._kb.search(question, city_ids or None, k=6)
        passages = [p for p in hits if self._kb.relevant(p)][:5]
        if not passages:
            return Advice(text="I couldn't find that in my travel guides, so I'd rather not guess. "
                               "Local tourism offices or your hotel are the best source for it.",
                          grounded=False)
        try:
            out = await self._llm.structured(
                AdvisorAnswer, ANSWER_SYSTEM.format(passages=_numbered(passages)),
                [*(history or [])[-4:], ("user", question)])
        except LLMError as e:
            log.info("advisor LLM unavailable (%s); quoting the best passage", e)
            top = passages[0]
            excerpt = top.content if len(top.content) <= 400 else top.content[:400].rsplit(" ", 1)[0] + "…"
            return Advice(text=f"From the {top.label} guide: “{excerpt}” [1]",
                          sources=_sources(passages, {1}))

        inline = {int(n) for n in _CITE.findall(out.answer)}
        valid = {n for n in inline | set(out.citations) if 1 <= n <= len(passages)}
        text = _CITE.sub(lambda mt: mt.group(0) if int(mt.group(1)) in valid else "", out.answer)
        if valid and not (inline & valid):  # cited in the field only: show the markers at the end
            text = text.rstrip() + " " + "".join(f"[{n}]" for n in sorted(valid))
        if not out.answerable or not valid:
            return Advice(text="My travel guides don't cover that clearly, so I'd rather not guess."
                          + (" " + text.strip() if out.answerable is False and text.strip() else ""),
                          grounded=False)
        # Renumber to 1..n in order of use, so a single source reads [1], not [3].
        order = {old: new for new, old in enumerate(sorted(valid), 1)}
        text = _CITE.sub(lambda mt: f"[{order[int(mt.group(1))]}]", text)
        sources = [s.model_copy(update={"n": order[s.n]}) for s in _sources(passages, valid)]
        return Advice(text=text.strip(), sources=sources)

    async def tips(self, request: TripRequest, places_name: str) -> list[GuideTip]:
        city = request.destination_city_id
        month = (request.start_date or dt.date.today()).strftime("%B")
        queries = [f"{places_name} stay safe scams", f"{places_name} respect local customs dress",
                   f"{places_name} getting around local transport", f"{places_name} permit required",
                   f"{places_name} weather in {month}"]
        if request.preferences.diet is not DietaryPreference.ANY:
            queries.append(f"{places_name} {request.preferences.diet.value} food")
        seen: dict[int, Passage] = {}
        for q in queries:
            for p in await self._kb.search(q, [city], k=3):
                if self._kb.relevant(p) and p.id not in seen:
                    seen[p.id] = p
        # Prefer the destination's own guide over India-wide pages.
        passages = sorted(seen.values(), key=lambda p: (p.city_id != city, -p.score))[:8]
        if not passages:
            return []
        prefs = request.preferences
        trip = (f"{places_name} in {month}, {request.travellers.total} traveller(s), "
                f"diet {prefs.diet.value}, interests {prefs.interests or 'general'}")
        try:
            draft = await self._llm.structured(
                TipsDraft, TIPS_SYSTEM.format(trip=trip, passages=_numbered(passages)),
                [("user", "Write the tips.")], role="fast")
        except LLMError as e:
            log.info("tips unavailable: %s", e)
            return []
        tips: list[GuideTip] = []
        for t in draft.tips[:4]:
            if 1 <= t.citation <= len(passages) and t.text.strip():
                p = passages[t.citation - 1]
                tips.append(GuideTip(text=_CITE.sub("", t.text).strip(),
                                     source=Source(n=t.citation, label=p.label, url=p.url)))
        return tips


def render_advice(a: Advice) -> str:
    if not a.sources:
        return a.text
    refs = "\n".join(f"[{s.n}] [{s.label}]({s.url})" for s in a.sources)
    return f"{a.text}\n\n<sub>Sources:\n{refs}\n{ATTRIBUTION}</sub>"
