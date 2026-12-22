"""Conversation-level types shared by the agents and the graph."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class ChoiceOption(BaseModel):
    label: str
    description: str = ""
    patch: dict[str, Any] = Field(default_factory=dict,
                                  description="TripRequest fields to set if chosen")
    action: str | None = Field(default=None, description="Graph action instead of a patch, e.g. "
                               "accept_price, replan, confirm_cancel, keep, rebook:2, cancel_trip")


class PendingKind(StrEnum):
    MISSING_INFO = "missing_info"
    CHOICE = "choice"


class PendingQuestion(BaseModel):
    kind: PendingKind
    text: str
    options: list[ChoiceOption] = Field(default_factory=list)
