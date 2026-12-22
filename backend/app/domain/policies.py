"""Cancellation / refund policies shared by flights, trains, buses and hotels."""

from pydantic import Field, model_validator

from app.domain.common import INR, DomainModel


class CancellationRule(DomainModel):
    """If cancelled at least `hours_before` the start, refund `refund_pct` minus `fee`."""

    hours_before: int = Field(ge=0)
    refund_pct: int = Field(ge=0, le=100)
    fee: INR = 0


class CancellationPolicy(DomainModel):
    refundable: bool
    rules: tuple[CancellationRule, ...] = ()
    summary: str

    @model_validator(mode="after")
    def _rules_sorted(self) -> "CancellationPolicy":
        hours = [r.hours_before for r in self.rules]
        if hours != sorted(hours, reverse=True):
            raise ValueError("rules must be ordered from earliest to latest cancellation")
        return self

    def refund_for(self, price: int, hours_before_start: float) -> int:
        """Refund amount if cancelled `hours_before_start` hours before the start."""
        if not self.refundable:
            return 0
        for rule in self.rules:
            if hours_before_start >= rule.hours_before:
                return max(0, price * rule.refund_pct // 100 - rule.fee)
        return 0


NON_REFUNDABLE = CancellationPolicy(refundable=False, summary="Non-refundable")
