"""The single shared state of the trip workflow, and the dependencies nodes receive at run time."""

import datetime as dt
import operator
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, TypedDict

from langchain_core.language_models import BaseChatModel

from app.config import Settings
from app.database import Sessions
from app.knowledge import KnowledgeBase


class TripState(TypedDict, total=False):
    user_id: str
    messages: Annotated[list[dict], operator.add]  # chat transcript: {"role", "content"}
    inbox: dict | None  # latest input to read: {"text": ...} or {"form": {...}}
    profile: dict  # saved preferences (home city, usual mode, interests) used as defaults
    details: dict  # TripDetails
    asked: list[str]  # optional questions already asked once (e.g. budget), never repeated
    question: str  # the follow-up question currently waiting for an answer

    mode_cards: list[dict]
    outbound_options: list[dict]
    return_options: list[dict]
    hotel_options: list[dict]
    outbound: dict | None  # selections (TransportOption / HotelOption dumps)
    inbound: dict | None
    hotel: dict | None

    budget: dict | None
    budget_accepted: bool  # the traveller chose to keep an over-budget plan
    weather: dict | None
    knowledge: list[dict]  # guide passages used for the itinerary
    itinerary: dict | None
    feedback: str  # what the validator wants the itinerary writer to fix
    issues: list[dict]
    corrections: int
    booking: dict | None
    stage: str


@dataclass
class Deps:
    """Injected per run (LangGraph runtime context), never checkpointed."""

    settings: Settings
    model: BaseChatModel | None
    kb: KnowledgeBase | None
    sessions: Sessions | None
    today: Callable[[], dt.date]
