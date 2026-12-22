"""What changed between two plan versions, in words the traveller cares about."""

from app.domain.plan import ActivityKind, Journey, TripPlan


def _sights(plan: TripPlan) -> list[str]:
    return [a.name for d in plan.days for a in d.activities if a.kind is ActivityKind.ATTRACTION]


def _journey(label: str, old: Journey | None, new: Journey | None) -> str | None:
    if old is None or new is None:
        return None
    if old.id == new.id:
        if old.arrival == new.arrival:
            return None
        return (f"{label}: same booking, new times: arrives {new.arrival:%a %d %b %H:%M} "
                f"(was {old.arrival:%H:%M})")
    return (f"{label}: {old.summary.split(' (')[0]} ({old.departure:%d %b %H:%M}) → "
            f"{new.summary.split(' (')[0]} ({new.departure:%d %b %H:%M})")


def diff_plans(old: TripPlan, new: TripPlan) -> list[str]:
    out: list[str] = []
    o, n = old.request, new.request
    if (o.start_date, o.end_date) != (n.start_date, n.end_date):
        out.append(f"Dates: {o.start_date:%d %b}–{o.end_date:%d %b} → "
                   f"{n.start_date:%d %b}–{n.end_date:%d %b}")
    if o.travellers != n.travellers:
        out.append(f"Travellers: {o.travellers.total} → {n.travellers.total}")
    for line in (_journey("Getting there", old.outbound, new.outbound),
                 _journey("Coming back", old.return_journey, new.return_journey)):
        if line:
            out.append(line)
    if old.stay and new.stay and (old.stay.hotel.id, old.stay.room.room_name) != (
            new.stay.hotel.id, new.stay.room.room_name):
        out.append(f"Hotel: {old.stay.hotel.name} ({old.stay.hotel.stars}★) → "
                   f"{new.stay.hotel.name} ({new.stay.hotel.stars}★, {new.stay.hotel.area_name})")
    before, after = _sights(old), _sights(new)
    added = [s for s in after if s not in before]
    removed = [s for s in before if s not in after]
    if added:
        out.append("Added: " + ", ".join(added))
    if removed:
        out.append("Dropped: " + ", ".join(removed))
    delta = new.costs.total - old.costs.total
    if delta:
        sign = "+" if delta > 0 else "−"
        out.append(f"Total: ₹{old.costs.total:,} → ₹{new.costs.total:,} ({sign}₹{abs(delta):,})")
    return out
