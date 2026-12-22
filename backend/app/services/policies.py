"""Cancellation policy templates (simplified versions of common Indian industry rules)."""

from app.domain.policies import NON_REFUNDABLE, CancellationPolicy, CancellationRule


def flight_policy(fare_type: str, full_service: bool) -> CancellationPolicy:
    if fare_type == "flexi":
        return CancellationPolicy(
            refundable=True,
            rules=(CancellationRule(hours_before=72, refund_pct=100, fee=999),
                   CancellationRule(hours_before=2, refund_pct=100, fee=1999)),
            summary="Flexi: ₹999 fee until 72h before, ₹1,999 until 2h before",
        )
    early, late = (3000, 3500) if full_service else (3500, 4000)
    return CancellationPolicy(
        refundable=True,
        rules=(CancellationRule(hours_before=72, refund_pct=100, fee=early),
               CancellationRule(hours_before=2, refund_pct=100, fee=late)),
        summary=f"Saver: ₹{early:,} fee until 72h before, ₹{late:,} until 2h before",
    )


TRAIN_FLAT_FEE = {"SL": 120, "3A": 180, "2A": 200, "1A": 240, "CC": 180, "EC": 200}


def train_policy(travel_class: str) -> CancellationPolicy:
    fee = TRAIN_FLAT_FEE.get(travel_class, 180)
    return CancellationPolicy(
        refundable=True,
        rules=(CancellationRule(hours_before=48, refund_pct=100, fee=fee),
               CancellationRule(hours_before=12, refund_pct=75),
               CancellationRule(hours_before=4, refund_pct=50)),
        summary=f"₹{fee} fee until 48h, 25% deducted until 12h, 50% until 4h, none after",
    )


def bus_policy() -> CancellationPolicy:
    return CancellationPolicy(
        refundable=True,
        rules=(CancellationRule(hours_before=24, refund_pct=90),
               CancellationRule(hours_before=12, refund_pct=75),
               CancellationRule(hours_before=4, refund_pct=50)),
        summary="90% refund until 24h, 75% until 12h, 50% until 4h",
    )


def hotel_policy(refundable: bool, free_cancel_hours: int, nights: int) -> CancellationPolicy:
    if not refundable:
        return NON_REFUNDABLE
    # After the free window the first night is charged.
    late_pct = 0 if nights <= 1 else 100 * (nights - 1) // nights
    return CancellationPolicy(
        refundable=True,
        rules=(CancellationRule(hours_before=free_cancel_hours, refund_pct=100),
               CancellationRule(hours_before=0, refund_pct=late_pct)),
        summary=f"Free cancellation until {free_cancel_hours}h before check-in, "
                "then first night charged",
    )
