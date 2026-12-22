"""Shared value types."""

from enum import StrEnum
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

# All money is whole Indian rupees. Integer maths avoids float rounding in budgets.
INR = Annotated[int, Field(ge=0, description="Amount in whole Indian rupees")]


class DomainModel(BaseModel):
    """Base for domain objects: immutable and strict about unknown fields.

    Computed fields appear in model_dump() output; they're dropped on input so a model can
    always be rebuilt from its own dump (stored plans, checkpoints) without loosening
    extra="forbid" for genuinely unknown keys."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _drop_computed(cls, data: Any) -> Any:
        if isinstance(data, dict) and cls.model_computed_fields:
            return {k: v for k, v in data.items() if k not in cls.model_computed_fields}
        return data


class Coordinates(DomainModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class TransportMode(StrEnum):
    FLIGHT = "flight"
    TRAIN = "train"
    BUS = "bus"
    CAB = "cab"
