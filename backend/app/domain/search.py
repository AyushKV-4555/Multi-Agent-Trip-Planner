"""Generic search result wrapper."""

from pydantic import BaseModel, ConfigDict, Field


class SearchResult[T](BaseModel):
    """Offers plus machine-readable context about why there are few or none.

    `notes` let an agent explain and recover ("sold out" calls for another date; "airport
    closed in winter" calls for another mode) instead of just seeing an empty list.
    """

    model_config = ConfigDict(frozen=True)

    items: list[T] = Field(default_factory=list)
    sold_out: int = Field(default=0, ge=0, description="Options that exist but are full")
    notes: list[str] = Field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.items
