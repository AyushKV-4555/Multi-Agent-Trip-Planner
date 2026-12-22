"""Shared value types."""

from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

# All money is whole Indian rupees. Integer maths avoids float rounding in budgets.
INR = Annotated[int, Field(ge=0, description="Amount in whole Indian rupees")]


class DomainModel(BaseModel):
    """Base for domain objects: immutable and strict about unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")


class Coordinates(DomainModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class TransportMode(StrEnum):
    FLIGHT = "flight"
    TRAIN = "train"
    BUS = "bus"
    CAB = "cab"
