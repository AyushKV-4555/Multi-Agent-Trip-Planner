"""The three LLM jobs, each a LangChain `prompt | model` chain:

1. understand one user message (structured extraction into `UserTurn`);
2. answer a destination question from retrieved passages (grounded RAG);
3. write the day-wise itinerary (structured output into `Itinerary`).

Short, unambiguous replies ("2", "yes", "train") are handled by rules first, saving a model call.
"""

import datetime as dt
import logging
import re

from langchain_core.language_models import BaseChatModel

from app import prompts
from app.config import Settings
from app.knowledge import Passage
from app.schemas import Itinerary, UserTurn

log = logging.getLogger(__name__)

class LLMUnavailable(RuntimeError):
    """No API key configured, or the provider failed after retries."""


def make_model(settings: Settings) -> BaseChatModel | None:
    if not settings.groq_api_key:
        return None
    from langchain_groq import ChatGroq

    return ChatGroq(model=settings.llm_model, temperature=settings.llm_temperature,
                    api_key=settings.groq_api_key, max_retries=2, timeout=60)


def _structured(model: BaseChatModel | None, schema: type):
    if model is None:
        raise LLMUnavailable("The language model isn't configured (set GROQ_API_KEY).")
    # Function calling: the mode that extracts reliably with Groq's gpt-oss models. The model now
    # and then emits a malformed tool call (HTTP 400 "tool_use_failed"); one retry fixes nearly all.
    return model.with_structured_output(schema, method="function_calling").with_retry(stop_after_attempt=2)


YES = {"yes", "y", "haan", "han", "ha", "ok", "okay", "confirm", "book", "book it", "go ahead", "sure",
       "theek hai", "thik hai", "done", "proceed", "accept"}
NO = {"no", "n", "nahi", "nahin", "na", "not now", "cancel", "keep mine"}
ORDINALS = {"first": 1, "second": 2, "third": 3, "fourth": 4, "fifth": 5, "pehla": 1, "doosra": 2,
            "dusra": 2, "teesra": 3, "tisra": 3}


def quick_parse(text: str) -> UserTurn | None:
    """Rules for the short replies people type at a choice: no model call needed."""
    t = re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()
    if t in YES:
        return UserTurn(intent="confirm")
    if t in NO:
        return UserTurn(intent="decline")
    if re.fullmatch(r"(option |number |no )?\d{1,2}", t):
        return UserTurn(intent="select_option", option_number=int(re.findall(r"\d+", t)[0]))
    words = t.split()
    if 1 <= len(words) <= 3 and words[0] in ORDINALS and all(w in ORDINALS or w in ("one", "option", "wala")
                                                               for w in words):
        return UserTurn(intent="select_option", option_number=ORDINALS[words[0]])
    for mode, names in {"flight": ("flight", "flights", "fly", "plane"), "train": ("train", "trains", "rail"),
                        "bus": ("bus", "buses")}.items():
        if t in names or t in {f"{n} se" for n in names}:
            return UserTurn(intent="trip_details", mode=mode)
    return None


async def understand(model: BaseChatModel | None, text: str, today: dt.date, known: str,
                     screen: str) -> UserTurn:
    quick = quick_parse(text)
    if quick:
        return quick
    chain = prompts.EXTRACT | _structured(model, UserTurn)
    try:
        return await chain.ainvoke({"message": text, "today": today.isoformat(),
                                    "weekday": today.strftime("%A"), "known": known, "screen": screen})
    except LLMUnavailable:
        raise
    except Exception as e:  # provider/network errors: surface as one kind
        log.warning("Extraction failed: %s", e)
        raise LLMUnavailable(f"The language model didn't respond ({type(e).__name__}).") from e


async def answer(model: BaseChatModel | None, question: str, city_name: str, passages: list[Passage]) -> str:
    """Grounded answer. With no relevant passages, say so without calling the model."""
    if not passages:
        return (f"I don't have information about that in my {city_name} travel guides, so I won't "
                "guess. I can help with sights, food, getting around, safety and timings there.")
    if model is None:
        raise LLMUnavailable("The language model isn't configured (set GROQ_API_KEY).")
    context = "\n\n".join(f"[{i}] ({p.section}) {p.text}" for i, p in enumerate(passages, 1))
    try:
        reply = await (prompts.ANSWER | model).ainvoke(
            {"city": city_name, "context": context, "question": question})
    except Exception as e:
        log.warning("Answer failed: %s", e)
        raise LLMUnavailable(f"The language model didn't respond ({type(e).__name__}).") from e
    sources = sorted({p.source for p in passages})
    return f"{reply.content.strip()}\n\n_Sources: {', '.join(sources)}_"


async def write_itinerary(model: BaseChatModel | None, facts: dict) -> Itinerary:
    chain = prompts.ITINERARY | _structured(model, Itinerary)
    try:
        return await chain.ainvoke(facts)
    except LLMUnavailable:
        raise
    except Exception as e:
        log.warning("Itinerary failed: %s", e)
        raise LLMUnavailable(f"The language model didn't respond ({type(e).__name__}).") from e
